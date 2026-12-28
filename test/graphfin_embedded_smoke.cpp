// Copyright 2022 AntGroup CO., Ltd.
// Licensed under the Apache License, Version 2.0.
//
// Standalone smoke test for GraphFin Embedded: opens a local database without a
// server, runs Cypher over graph + native series, reopens it, and checks that
// server-only procedures fail cleanly in embedded mode.
//
// Built only in the GRAPH_FIN_EMBEDDED profile (see src/BuildGraphFinEmbedded.cmake).

#include <cstdint>
#include <exception>
#include <filesystem>
#include <iostream>
#include <string>

#include "graphfin/graphfin.h"
#include "lgraph/lgraph_exceptions.h"

namespace {

int failures = 0;

void Expect(bool cond, const std::string& what) {
    if (!cond) {
        ++failures;
        std::cerr << "FAIL: " << what << std::endl;
    } else {
        std::cout << "ok: " << what << std::endl;
    }
}

void ExpectEq(const std::string& actual, const std::string& expected, const std::string& what) {
    if (actual != expected) {
        ++failures;
        std::cerr << "FAIL: " << what << "\n  expected: " << expected << "\n  actual:   "
                  << actual << std::endl;
    } else {
        std::cout << "ok: " << what << " -> " << actual << std::endl;
    }
}

}  // namespace

int main() {
    namespace fs = std::filesystem;
    const std::string dir = "./graphfin_embedded_smoke_db";
    fs::remove_all(dir);

    graphfin::Database db = graphfin::Database::Open(dir);

    // A plain expression needs no server and no explicit transaction.
    {
        auto res = db.Query("RETURN 1 AS n");
        ExpectEq(res.Dump(false), "[{\"n\":1}]", "RETURN 1");
    }

    // Graph + native series DDL and writes through Cypher.
    db.Exec("CALL db.createVertexLabel('Sensor', 'id', 'id', 'INT64', false)");
    db.Exec(
        "CALL db.createSeriesField('Sensor', 'readings', "
        "[{name:'temperature', type:'DOUBLE'}, {name:'humidity', type:'INT64'}], {}) "
        "YIELD field RETURN field");
    db.Exec("CREATE (s:Sensor {id:1})");
    db.Exec(
        "MATCH (s:Sensor {id:1}) CALL series.append_batch(s, 'readings', "
        "[{ts: 1704153600000000, temperature: 21.5, humidity: 40}, "
        "{ts: 1704240000000000, temperature: 22.5, humidity: 45}]) "
        "YIELD written RETURN written");

    // 2024-01-02 12:00:00 falls between the two observations: the floor point
    // (2024-01-02 00:00:00, temperature 21.5, humidity 40) is returned.
    {
        auto res = db.Query(
            "MATCH (s:Sensor {id:1}) RETURN "
            "series.as_of(s, 'readings', 1704196800000000) AS reading");
        const std::string dump = res.Dump(false);
        Expect(res.Size() == 1, "as_of returns one row");
        Expect(dump.find("\"temperature\":21.5") != std::string::npos,
               "as_of floor temperature 21.5: " + dump);
        Expect(dump.find("\"humidity\":40") != std::string::npos,
               "as_of floor humidity 40: " + dump);
        Expect(dump.find("2024-01-02 00:00:00") != std::string::npos,
               "as_of floor timestamp: " + dump);
    }
    {
        auto res = db.Query(
            "MATCH (s:Sensor {id:1}) RETURN "
            "series.as_of(s, 'readings', 1704196800000000, 'temperature') AS t");
        ExpectEq(res.Dump(false), "[{\"t\":21.5}]", "as_of scalar form");
    }
    {
        auto res = db.Query(
            "MATCH (s:Sensor {id:1}) RETURN series.as_of(s, 'readings', 1000) AS before");
        ExpectEq(res.Dump(false), "[{\"before\":null}]", "as_of before first point is null");
    }

    // Reopen the same directory: data persists without any server process.
    db = graphfin::Database::Open(dir, graphfin::OpenOptions());
    {
        auto res = db.Query(
            "MATCH (s:Sensor {id:1}) RETURN "
            "series.as_of(s, 'readings', 1704300000000000, 'humidity') AS h");
        ExpectEq(res.Dump(false), "[{\"h\":45}]", "reopen persists series");
    }

    // create_if_not_exist=false refuses a missing path instead of creating it.
    {
        graphfin::OpenOptions no_create;
        no_create.create_if_not_exist = false;
        try {
            graphfin::Database missing =
                graphfin::Database::Open("./graphfin_embedded_missing_db", no_create);
            Expect(false, "missing db without create_if_not_exist must fail");
        } catch (const lgraph_api::LgraphException& e) {
            Expect(std::string(e.what()).find("does not exist") != std::string::npos,
                   std::string("missing db error: ") + e.what());
        }
    }

    // Invalid Cypher throws, and the database stays usable afterwards.
    try {
        db.Query("MATCH (n RETURN n");
        Expect(false, "invalid Cypher must fail");
    } catch (const std::exception& e) {
        Expect(true, std::string("invalid Cypher rejected: ") + e.what());
    }
    {
        auto res = db.Query("MATCH (s:Sensor {id:1}) RETURN count(s) AS n");
        ExpectEq(res.Dump(false), "[{\"n\":1}]", "database usable after a failed query");
    }

    // Server-only capabilities fail with a clean error in embedded mode.
    try {
        db.Query("CALL dbms.ha.clusterInfo()");
        Expect(false, "dbms.ha.clusterInfo must fail in embedded mode");
    } catch (const lgraph_api::LgraphException& e) {
        Expect(std::string(e.what()).find("Cannot be called in embedded mode") !=
                   std::string::npos,
               std::string("dbms.ha.clusterInfo error: ") + e.what());
    }
    try {
        db.Query("CALL dbms.takeSnapshot()");
        Expect(false, "dbms.takeSnapshot must fail in embedded mode");
    } catch (const std::exception& e) {
        Expect(std::string(e.what()).find("dbms.takeSnapshot") != std::string::npos,
               std::string("dbms.takeSnapshot error: ") + e.what());
    }

    std::cout << "EngineVersion=" << graphfin::Database::EngineVersion() << std::endl;
    if (failures != 0) {
        std::cerr << failures << " check(s) failed" << std::endl;
        return 1;
    }
    std::cout << "graphfin_embedded_smoke: ALL PASSED" << std::endl;
    return 0;
}

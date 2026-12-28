// Copyright 2022 AntGroup CO., Ltd.
// Licensed under the Apache License, Version 2.0.
#pragma once

#include <memory>
#include <string>

#include "lgraph/lgraph_result.h"

namespace graphfin {

/** Options for opening an embedded GraphFin database. */
struct OpenOptions {
    /** True (default): persist committed transactions through the WAL and fsync.
     *  False: asynchronous LMDB writes (MDB_NOSYNC), suitable for bulk loading
     *  when losing the latest writes on a crash is acceptable. */
    bool durable = true;

    /** True (default): create the database directory if it does not exist. */
    bool create_if_not_exist = true;
};

/** An in-process GraphFin database (GraphFin Embedded).
 *
 * Owns one lgraph::Galaxy rooted at a local directory. Statements run through
 * the Cypher engine inside the calling process; no server, REST/RPC/Bolt
 * listener, HA or sharding component is started. A statement runs in its own
 * transaction, like one request to GraphFin Server.
 *
 * One owning process per database directory is the supported model, and a
 * database handle must not be inherited across fork(). See the GraphFin
 * Embedded design notes for the concurrency and compatibility contract.
 */
class Database {
 public:
    /** Opens (or creates) a database at `path` with default options. */
    static Database Open(const std::string& path);

    /** Opens (or creates) a database at `path`. */
    static Database Open(const std::string& path, const OpenOptions& options);

    ~Database();
    Database(Database&&) noexcept;
    Database& operator=(Database&&) noexcept;
    Database(const Database&) = delete;
    Database& operator=(const Database&) = delete;

    /** Runs one Cypher statement (GQL is not accepted by this entry point yet)
     *  and returns its result.
     *
     * Throws lgraph_api::LgraphException subclasses on errors (for example
     * lgraph_api::CypherException, lgraph_api::InputError, ...). */
    lgraph_api::Result Query(const std::string& statement);

    /** Runs one statement and discards its result (DDL and write helper). */
    void Exec(const std::string& statement);

    /** Engine compatibility version (the TuGraph version this build is based
     *  on), e.g. "4.5.2". This is not the GraphFin product version. */
    static std::string EngineVersion();

 private:
    struct Impl;
    explicit Database(std::unique_ptr<Impl> impl);
    std::unique_ptr<Impl> impl_;
};

}  // namespace graphfin

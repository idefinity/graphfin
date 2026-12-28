// Copyright 2022 AntGroup CO., Ltd.
// Licensed under the Apache License, Version 2.0.
#include "graphfin/graphfin.h"

#include <memory>
#include <string>
#include <utility>

#include "core/defs.h"
#include "core/version_info.h"
#include "cypher/execution_plan/runtime_context.h"
#include "cypher/execution_plan/scheduler.h"
#include "db/galaxy.h"
#include "lgraph/lgraph_exceptions.h"

namespace graphfin {

namespace {

constexpr const char* kDefaultGraph = "default";

}  // namespace

struct Database::Impl {
    std::unique_ptr<lgraph::Galaxy> galaxy;
};

Database::Database(std::unique_ptr<Impl> impl) : impl_(std::move(impl)) {}

Database::~Database() = default;

Database::Database(Database&&) noexcept = default;

Database& Database::operator=(Database&&) noexcept = default;

Database Database::Open(const std::string& path) {
    return Open(path, OpenOptions());
}

Database Database::Open(const std::string& path, const OpenOptions& options) {
    if (path.empty()) {
        THROW_CODE(InputError, "Database path must not be empty.");
    }
    lgraph::Galaxy::Config config;
    config.dir = path;
    config.durable = options.durable;
    config.optimistic_txn = false;
    config.load_plugins = false;

    auto galaxy = std::make_unique<lgraph::Galaxy>(config, options.create_if_not_exist, nullptr);
    auto impl = std::make_unique<Impl>();
    impl->galaxy = std::move(galaxy);
    return Database(std::move(impl));
}

lgraph_api::Result Database::Query(const std::string& statement) {
    if (!impl_ || !impl_->galaxy) {
        THROW_CODE(InvalidGalaxy, "Database is not open.");
    }
    cypher::RTContext ctx(nullptr, impl_->galaxy.get(), lgraph::_detail::DEFAULT_ADMIN_NAME,
                           kDefaultGraph, true);
    cypher::Scheduler scheduler;
    cypher::ElapsedTime elapsed;
    scheduler.Eval(&ctx, lgraph_api::GraphQueryType::CYPHER, statement, elapsed);
    if (!ctx.result_) {
        THROW_CODE(InternalError, "Cypher execution produced no result object.");
    }
    return std::move(*ctx.result_);
}

void Database::Exec(const std::string& statement) { (void)Query(statement); }

std::string Database::EngineVersion() { return lgraph::version::ShortVersion(); }

}  // namespace graphfin

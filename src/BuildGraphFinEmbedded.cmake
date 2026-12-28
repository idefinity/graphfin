# GraphFin Embedded: server-free query library (GRAPH_FIN_EMBEDDED=ON).
#
# The public surface is include/graphfin/graphfin.h. This target links the core
# storage/transaction library (`lgraph`) and the Cypher execution library
# (`lgraph_cypher_lib`) only; it does not depend on lgraph_server_lib, Bolt,
# brpc, braft, cpprest server code, REST/RPC, or Prometheus.

set(TARGET_GRAPHFIN_EMBEDDED graphfin_embedded)

add_library(${TARGET_GRAPHFIN_EMBEDDED} SHARED
        graphfin/graphfin.cpp)

set_target_properties(${TARGET_GRAPHFIN_EMBEDDED} PROPERTIES
        OUTPUT_NAME "graphfin"
        POSITION_INDEPENDENT_CODE ON)
if (UNIX AND NOT APPLE)
    # The embedded library must resolve everything it calls itself: do not
    # leave undefined symbols for the host application to satisfy.
    set_property(TARGET ${TARGET_GRAPHFIN_EMBEDDED} APPEND_STRING
            PROPERTY LINK_FLAGS " -Wl,--no-undefined")
endif ()

target_include_directories(${TARGET_GRAPHFIN_EMBEDDED} PUBLIC
        ${LGRAPH_INCLUDE_DIR})

target_link_libraries(${TARGET_GRAPHFIN_EMBEDDED}
        PUBLIC
        lgraph
        lgraph_cypher_lib
        PRIVATE
        cpprest
        ${Boost_LIBRARIES}
        OpenSSL::ssl
        OpenSSL::crypto
        dl
        pthread
        rt
        z)

if (WITH_TESTS)
    add_executable(graphfin_embedded_smoke
            ${LGRAPH_ROOT_DIR}/test/graphfin_embedded_smoke.cpp)
    target_link_libraries(graphfin_embedded_smoke PRIVATE graphfin_embedded)
endif ()

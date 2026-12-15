add_library(usermod_qnx INTERFACE)
target_sources(usermod_qnx INTERFACE ${CMAKE_CURRENT_LIST_DIR}/modqnx.c ${CMAKE_CURRENT_LIST_DIR}/qnxpy_core_mp.c)
target_include_directories(usermod_qnx INTERFACE ${CMAKE_CURRENT_LIST_DIR} ${CMAKE_CURRENT_LIST_DIR}/../../src)
target_link_libraries(usermod INTERFACE usermod_qnx)

cmake_minimum_required(VERSION 3.16)
project(ragrc VERSION 1.0.0 LANGUAGES CXX)

include(FetchContent)

# ragrc reuses Ragtime's Data2G protocol and core state machines.
set(RAGTIME_APP OFF CACHE BOOL "" FORCE)
set(RAGTIME_TESTS OFF CACHE BOOL "" FORCE)
set(RAGTIME_HAMLIB OFF CACHE BOOL "" FORCE)
set(RAGTIME_PIPEWIRE OFF CACHE BOOL "" FORCE)
set(RAGTIME_PICTURES OFF CACHE BOOL "" FORCE)
set(RAGTIME_HEIF OFF CACHE BOOL "" FORCE)
set(RAGTIME_RNNOISE OFF CACHE BOOL "" FORCE)
set(RAGTIME_BUILD_SOTTO OFF CACHE BOOL "" FORCE)
set(RAGTIME_BUILD_WX OFF CACHE BOOL "" FORCE)
set(RAGTIME_BUILD_HAMLIB OFF CACHE BOOL "" FORCE)
set(RAGTIME_BUILD_IMAGE_LIBS OFF CACHE BOOL "" FORCE)

FetchContent_Declare(
    ragtime_upstream
    GIT_REPOSITORY https://github.com/baitisj/ragtime.git
    GIT_TAG 8e33a5c45f497cf97f72bac3278e88fc91e3c6af
    GIT_SHALLOW FALSE
)
FetchContent_MakeAvailable(ragtime_upstream)

add_executable(ragrc cli/ragrc.cpp)
target_link_libraries(ragrc PRIVATE ragtime_core)
ragtime_warnings(ragrc)
install(TARGETS ragrc RUNTIME DESTINATION bin)

include(CTest)
if(BUILD_TESTING)
    find_package(Python3 COMPONENTS Interpreter REQUIRED)
    add_test(
        NAME ragrc_loopback
        COMMAND ${CMAKE_COMMAND} -E env RAGRC_BINARY=$<TARGET_FILE:ragrc>
                ${Python3_EXECUTABLE} -m unittest discover -s ${CMAKE_CURRENT_SOURCE_DIR}/cli/tests -v
    )
endif()

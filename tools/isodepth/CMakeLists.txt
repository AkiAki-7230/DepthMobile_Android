cmake_minimum_required(VERSION 3.22)
project(depthmobile_isodepth LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(GEOMETRY_DIR ../../app/src/main/cpp)

add_library(isodepth_geometry STATIC
    ${GEOMETRY_DIR}/IsodepthGeometry.cpp
    ${GEOMETRY_DIR}/IsodepthSpline.cpp)
target_include_directories(isodepth_geometry PUBLIC ${GEOMETRY_DIR})

add_executable(isodepth_export export.cpp)
target_link_libraries(isodepth_export PRIVATE isodepth_geometry)

include(CTest)
if(BUILD_TESTING)
    add_executable(isodepth_test geometry_test.cpp)
    target_link_libraries(isodepth_test PRIVATE isodepth_geometry)
    add_test(NAME isodepth_geometry COMMAND isodepth_test)
endif()

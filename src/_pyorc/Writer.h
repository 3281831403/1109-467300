#ifndef WRITER_H
#define WRITER_H

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include "orc/OrcFile.hh"

#include "Converter.h"
#include "UseGuard.h"
#include "verguard.h"

namespace py = pybind11;

class Writer
{
  private:
    std::unique_ptr<orc::OutputStream> outStream;
    std::unique_ptr<orc::Writer> writer;
    std::unique_ptr<orc::ColumnVectorBatch> batch;
    std::unique_ptr<Converter> converter;
    uint64_t batchSize;
    uint64_t batchItem;
    UseFlag useFlag;
    bool closed;
    bool rejectBadRows;
    py::list rejectedRows;
    py::list receipts;
    py::object lastRejectedRow;
    void writeImpl(py::object);
    py::object writeRow(py::object);
    void flushBatch();

  public:
    uint64_t currentRow;

    Writer(py::object,
           py::object,
           uint64_t = 1024,
           uint64_t = 67108864,
           uint64_t = 10000,
           int = 1,
           int = 0,
           uint64_t = 65536,
           std::set<uint64_t> = {},
           double = 0.05,
           py::object = py::none(),
           unsigned int = 0,
           py::object = py::none(),
           double = 0.0,
           double = 0.0,
           py::object = py::none(),
           unsigned int = 65536,
           bool = false);
    bool onErrorRaise;
    void addUserMetadata(py::str, py::bytes);
    py::object write(py::object);
    void writeStrict(py::object);
    uint64_t writerows(py::iterable);
    uint64_t writerowsStrict(py::iterable);
    py::list writeWithRejects(py::iterable);
#if ORC_VERSION_AT_LEAST(1, 9, 0)
    uint64_t writeIntermediateFooter();
#endif
    void close();
    py::list rejected_rows();
    py::list accepted_rows();
    py::object last_rejected_row();
    bool rejectsBadRows() const { return rejectBadRows; }
    ~Writer() {};
};

#endif

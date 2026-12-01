#ifndef CONVERTER_H
#define CONVERTER_H

#include <cstdint>
#include <map>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "orc/OrcFile.hh"

#include <pybind11/pybind11.h>

namespace py = pybind11;

struct FailureContext
{
    bool set = false;
    std::string path;
    uint64_t columnId = 0;
};

extern thread_local FailureContext writeFailure;

struct ConverterState
{
    orc::ColumnVectorBatch* batch;
    uint64_t rowId;
    uint64_t numElements;
    bool hasNulls;
    bool hasNotNullCell;
    char notNullValue;
    int64_t offset;
    size_t bufferSize;
    std::map<unsigned char, uint64_t> childOffsets;
    std::vector<std::unique_ptr<ConverterState>> children;
    std::vector<int64_t> intValues;
    bool isString = false;
    const char* stringData = nullptr;
    int64_t stringLength = 0;

    ConverterState(orc::ColumnVectorBatch* batch_, uint64_t rowId_)
      : batch(batch_)
      , rowId(rowId_)
      , numElements(batch_->numElements)
      , hasNulls(batch_->hasNulls)
      , hasNotNullCell(false)
      , notNullValue(1)
      , offset(0)
      , bufferSize(0)
    {}
};

class Converter
{
  protected:
    bool hasNulls;
    const char* notNull = nullptr;
    py::object nullValue = py::none();
    std::string path;
    uint64_t columnId;

  public:
    Converter(py::object nv, std::string path_ = "", uint64_t columnId_ = 0)
      : nullValue(nv)
      , path(std::move(path_))
      , columnId(columnId_) {};
    virtual ~Converter() = default;
    virtual py::object toPython(uint64_t) = 0;
    virtual void write(orc::ColumnVectorBatch*, uint64_t, py::object) = 0;
    virtual void reset(const orc::ColumnVectorBatch&);
    virtual void clear() {};
    virtual std::unique_ptr<ConverterState> snapshot(
      const orc::ColumnVectorBatch&, uint64_t);
    virtual void restore(const ConverterState&);
    virtual std::string getPath() { return path; };
    virtual uint64_t getColumnId() { return columnId; };
    virtual uint64_t getMaxColumnId() { return columnId; };
    virtual py::object writeChecked(orc::ColumnVectorBatch* batch,
                                    uint64_t rowId,
                                    py::object elem);
};

std::unique_ptr<Converter>
createConverter(const orc::Type*,
                unsigned int,
                py::dict,
                py::object,
                py::object,
                std::string = "",
                uint64_t = 0);

#endif

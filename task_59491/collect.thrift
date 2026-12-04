// Minimal reconstruction of the two collection services named in
// GSB1109-PERSONAL-59491:
//   站表 (StationTable)  -> A's connection, method fetch
//   表码 (TableCode)     -> B's connection, method fetch
//
// The prompt does not ship the original .thrift files or raw bytes, so this
// IDL only pins the protocol facts the correlation depends on: both services
// expose a method named `fetch` with the same wire-compatible return type,
// and StationTable additionally carries the sequence-0 one-way notification
// that A sent after its fetch.  Method names in the merged transcript use the
// collector's Chinese service labels (`站表:fetch`, `表码:fetch`); the
// registry maps those labels onto the identifiers below.

struct FetchData {
    1: list<string> lines
}

service StationTable {
    FetchData fetch()
    oneway void notify(1: string event)
}

service TableCode {
    FetchData fetch()
}

struct Inner {
    1: i32 code
    3: i16 reading
    6: bool flag
}

struct SensorSummary {
    2: i32 temp
    14: Inner inner
    25: bool alarm
}

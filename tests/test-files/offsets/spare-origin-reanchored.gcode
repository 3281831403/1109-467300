(same unregistered spare origin, but an explicit original override line re-anchors it)
G21 G90 G54
G10 L2 P1 X10 Y20 Z0
G1 Z5
G1 X21 Y25
G10 L2 P2 X5 Y20 Z0
G55
G1 Y30
G10 L20 P2 X21 Y30 Z5
G1 Y40
M2

import logging

STATE_CHANGE_KEYPAD = "keypad"
STATE_CHANGE_PARTITION = "partition"
STATE_CHANGE_REALTIME_CID= "realtime_cid"
STATE_CHANGE_ZONE = "zone"
STATE_CHANGE_ZONE_BYPASS = "zone_bypass"

PANEL_TYPE_DSC = "DSC"
PANEL_TYPE_HONEYWELL = "HONEYWELL"
PANEL_TYPE_UNO = "UNO"

# Maximum number of partitions supports by the EVL
MAX_PARTITIONS = 8

# Maximum number of zones supported by the EVL based on version
EVL3_MAX_ZONES = 64
EVL4_MAX_ZONES = 128

# Logging level use for logging protocol-level information
PROTOCOL_DEBUG = logging.DEBUG


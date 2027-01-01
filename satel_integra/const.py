"""Constants for the Satel Integra integration."""

FRAME_START = bytes([0xFE, 0xFE])
FRAME_END = bytes([0xFE, 0x0D])

FRAME_SPECIAL_BYTES = bytes([0xFE])
FRAME_SPECIAL_BYTES_REPLACEMENT = bytes([0xFE, 0xF0])

TCP_CONNECT_TIMEOUT = 10

MESSAGE_RESPONSE_TIMEOUT = 5
# An ETHM-1 answers "Busy!" to a client that reconnects right after a disconnect,
# before it has released the previous session (measured: free again after 50 ms).
BUSY_RETRY_DELAY = 0.5
# Time to collect commands issued together (e.g. a group of outputs) into one frame
COMMAND_GROUPING_DELAY = 0.05
KEEPALIVE_INTERVAL = 15
# Re-send the monitoring request this often on an unchanged connection. Per the
# protocol the module then re-sends the state of all monitored commands.
MONITORING_REFRESH_INTERVAL = 300

# Interval between 0x7F new data requests when the module does not support
# monitoring mode (ETHM-1 on older INTEGRA firmware) and states are polled.
POLLING_INTERVAL = 0.1

# A queued control command (arm, disarm, outputs) older than this is not sent.
CONTROL_COMMAND_TTL = 3

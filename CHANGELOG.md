# Changelog

## [1.8.0](https://github.com/c-soft/satel_integra/compare/1.7.1...1.8.0) - 2026-12-05

### What’s Changed

- #107 - Fix encrypted connections failing to restart after 256 reconnections (@Tommatheussen)
- #105 - Add proper text decoding (@Tommatheussen)
- #104 - Add panel clock reading and setting (@c-soft)
- #102 - Add tamper alarm and tamper alarm memory states to zones (@c-soft)

## [1.7.1](https://github.com/c-soft/satel_integra/compare/1.7.0...1.7.1) - 2026-11-21

### What’s Changed

- #101 - Add alarm and alarm memory states to zones (@c-soft)

## [1.7.0](https://github.com/c-soft/satel_integra/compare/1.6.0...1.7.0) - 2026-11-12

### What’s Changed

- #100 - Don't trigger violation only callback on tamper or bypass state changes  (@Tommatheussen)
- #98 - Add panel scanning (@Tommatheussen)
- #97 - Add bypass state to zones (@Tommatheussen)
- #96 - Add tamper state to zones (@Tommatheussen)
- #95 - Refactor message handling into dedicated handler registry (@Tommatheussen)
- #94 - Enhance panel info with max zones, outputs, and partitions (@Tommatheussen)

## [1.6.0](https://github.com/c-soft/satel_integra/compare/1.5.0...1.6.0) - 2026-10-19

### What’s Changed

- #93 - Make outputs represent full states (@Tommatheussen)
- #92 - Make zones represent full states (@Tommatheussen)
- #91 - Add dedicated callback registration methods (@Tommatheussen)
- #90 - Add result reporting and validation to other control commands (@Tommatheussen)
- #86 - Add wait_for_result to set_output: report the panel's result for output commands (@arturotolinski)
- #89 - Add some specific trouble entries (@Tommatheussen)
- #88 - Allow awaited messages to be grouped (@Tommatheussen)
- #87 - Add initial system status functionality (@Tommatheussen)
- #85 - Add an ETHM-1 Plus simulator with reproduction tests (@arturotolinski)
- #82 - Never send control commands late after a link outage (@arturotolinski)
- #81 - Keep monitoring enabled on every connection (@arturotolinski)
- #84 - Bound the TCP connect time and stop logging the user code (@arturotolinski)
- #83 - Accept 16-byte zone/output masks and keep reading after a bad frame (@arturotolinski)
- #80 - Group write commands into a single frame (@xMikooo)
- #78 - Track connection state after validating connection (@Tommatheussen)

## [1.5.0](https://github.com/c-soft/satel_integra/compare/1.4.0...1.5.0) - 2026-09-06

### What’s Changed

- #77 - Add RTC and status bits model (@Tommatheussen)
- #76 - Improve monitoring error handling (@Tommatheussen)
- #75 - Simplify typed read message specifications (@Tommatheussen)
- #74 - Add proper Result message handling (@Tommatheussen)
- #73 - Clean up reconnection tasks on connection close (@Tommatheussen)
- #72 - Add unsubscribe functionality to connection status callbacks (@Tommatheussen)

## [1.4.0](https://github.com/c-soft/satel_integra/compare/1.3.1...1.4.0) - 2026-05-16

### What’s Changed

- #71 - Add str representation to firmware (@Tommatheussen)
- #70 - Change firmware release_date type to string (@Tommatheussen)
- #69 - Enhance read message handling and validation tests (@Tommatheussen)
- #68 - Add ability to read partition information (@Tommatheussen)

## [1.3.1](https://github.com/c-soft/satel_integra/compare/1.3.0...1.3.1) - 2026-05-06

### What’s Changed

- #67 - Ignore Read Event messages (@Tommatheussen)
- #66 - Don't raise on unknown incoming commands (@Tommatheussen)

## [1.3.0](https://github.com/c-soft/satel_integra/compare/1.2.2...1.3.0) - 2026-05-02

### What’s Changed

- #65 - Change keepalive message (@Tommatheussen)
- #64 - Add ability to read output information (@Tommatheussen)
- #63 - Add ability to read zone information (@Tommatheussen)
- #62 - Add ability to read panel information (@Tommatheussen)
- #61 - Remove duplication between Read and Write commands (@Tommatheussen)

## [1.2.2](https://github.com/c-soft/satel_integra/compare/1.2.1...1.2.2) - 2026-04-26

### What’s Changed

- #60 - Harden keepalive loop (@Tommatheussen)

## [1.2.1](https://github.com/c-soft/satel_integra/compare/1.2.0...1.2.1) - 2026-04-17

### What’s Changed

- #59 - Include exceptions in top level exports (@Tommatheussen)

## [1.2.0](https://github.com/c-soft/satel_integra/compare/1.1.1...1.2.0) - 2026-04-16

### What’s Changed

- #58 - Add keepalive disconnection on send failure (@Tommatheussen)
- #56 - Add connection callback (@Tommatheussen)
- #55 - Add zone temperature reading (@Tommatheussen)
- #53 - Add exceptions to connection logic (@Tommatheussen)

## [1.1.1](https://github.com/c-soft/satel_integra/compare/1.1.0...1.1.1) - 2026-04-13

### What’s Changed

- #54 - Harden keepalive loop timing (@Tommatheussen)

## [1.1.0](https://github.com/c-soft/satel_integra/compare/1.0.0...1.1.0) - 2026-03-31

### 1.1.1

#### What’s Changed

- #51 - Allow protocol verification during connect (@Tommatheussen)
- #50 - Update release action (@Tommatheussen)
- #49 - Update CI Action (@Tommatheussen)
- #48 - Update release drafter (@Tommatheussen)

## [1.0.0](https://github.com/c-soft/satel_integra/compare/0.3.7...1.0.0) - 2026-03-08

This release represents a major internal rewrite of the library. The codebase has been refactored into smaller, dedicated modules, improving maintainability and enabling proper automated testing. This new structure makes it easier to extend the library and allows faster and safer incremental updates going forward.

Two frequently requested improvements are included in this release: command queuing to improve reliability when sending commands rapidly, and encrypted communication support for installations where encryption is required.

### 🚀 Key Improvements

#### Command Queuing

A command queue has been introduced to ensure commands are processed sequentially by the panel. Previously, sending multiple commands in quick succession would cause commands to be ignored  due to the panel’s strict communication flow.

With the new queuing system, commands are now reliably scheduled and processed in order. This significantly improves stability for integrations and automation systems that issue rapid command sequences.

#### Encrypted Communication

Support for encrypted connections has been added, enabling secure communication with panels configured for encryption. This improves compatibility with installations that require encrypted communication and allows the library to be used in more security-sensitive environments.

### ⚠️ Breaking Changes & Migration Guide

Due to the architectural redesign, several APIs have changed. The most important changes and how to adapt existing code are described below.

#### Controller Startup

Previously, the `monitor_status` method handled several responsibilities:

- registering callbacks
- starting the monitoring loop
- enabling monitoring mode
- handling internal communication tasks

This has now been split into two clearer steps:

- `register_callbacks(...)` registers the callbacks
- `start(...)` starts the controller and internal tasks

##### Before

```python
self.controller.monitor_status(
    partitions_update_callback,
    zones_update_callback,
    outputs_update_callback,
)




```
##### After

Callbacks must first be registered, after which the controller is started.
The callback parameters remain in the same order, and monitoring mode is controlled via the `enable_monitoring` parameter.

```python
self.controller.register_callbacks(
    partitions_update_callback,
    zones_update_callback,
    outputs_update_callback,
)

await self.controller.start(enable_monitoring=True)




```
#### Callback Signature Changes

Zone and output callbacks previously received nested dictionaries. In the old signature: `dict[str, dict[int, int]]`, the outer key was always `"zones"` or `"outputs"`.

Callbacks now receive a direct mapping of IDs to their status values, with this signature: `dict[int, int]`
This simplifies the callback interface and removes the unnecessary wrapper structure.

#### Connection Busy Check

The `connect()` method now performs a busy check by default to determine whether the panel is already connected to another application.

If the panel responds with a `Busy` message, the library will treat this as a connection failure.
This behavior can be disabled using the new parameter on the `connect` method: `check_busy`

#### Async `close()`

The `close()` method is now asynchronous because the library needs to properly shut down internal async tasks.
Code calling `close()` must now await it.

#### Keep-Alive Handling

Previously, applications often needed to create a separate task to periodically call `keep_alive`.

This is no longer necessary. When `start()` is called, the library now automatically starts and manages the internal keep-alive mechanism.
Existing manual keep-alive implementations can therefore be removed.

#### Removed `loop` Parameter

The `loop` parameter on `AsyncSatel` has been removed.
It had not been used internally for quite some time and has now been cleaned up as part of the refactor.

### 📦 All Changes

#### Improvements

- #47 - Add ability to disable panel responsiveness check during connect (@Tommatheussen)
- #45 - Adjusting start logic and message clearing (@Tommatheussen)
- #44 - Adjust some connection logic (@Tommatheussen)
- #41 - Handle connection where the device is busy (@Tommatheussen)
- #42 - Add encrypted communication (@wasilukm)
- #37 - Added structured messages (@Tommatheussen)
- #36 - Added connection class (@Tommatheussen)
- #33 - Added structured commands (@Tommatheussen)
- #43 - Improve startup logic (@Tommatheussen)
- #40 - Add message queuing  (@Tommatheussen)

#### Project / CI

- #46 - Set missing license field in pyproject file (@Tommatheussen)
- #39 - Add a release workflow via Github Actions (@Tommatheussen)
- #38 - Fix action issues (@Tommatheussen)
- #35 - Adjust project setup (@Tommatheussen)

## [0.3.7](https://github.com/c-soft/satel_integra/compare/0.3.6...0.3.7) -2022-07-05

- Integrated fix for Python 3.10 compatibility

## 0.3.3 - 2019-03-07

- Added ENTRY_TIME status to display "DISARMING" status in HA
- Fixed issue with unhandled connection error causing HomeAssistant to give up on coommunication with eth module completely

## 0.3.2 - 2019-02-18

- Fixed status issues
- Introduced "pending status"

## 0.3.1 - 2019-02-13

- improved robustness when connection disappears
- fixed issues with "status unknown" which caused blocking of the functionality in HA
- still existing issues with alarm status - to be fixed

## 0.2.0 - 2018-12-20

- Integrated changes from community: added monitoring of ouitputs.
- Attempt at fixing issue with "state unknown" of the alarm. Unfortunately unsuccessful.

## 0.1.0 - 2017-08-24

- First release on PyPI.

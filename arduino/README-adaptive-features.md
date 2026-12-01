# Selected adaptive-PWM firmware

The maintained physical firmware is `arduino/main/main.ino`. The previous
`arduino/new_main_adaptive_pwm_with_savingPulseInEEPROM_FIX` path remains as
a compatibility symlink to the selected sketch. The older extensionless
`new_main_adaptive_pwm_with_savingPulseInEEPROM` file remains a historical
snapshot.

The `ODOM1` telemetry contract is implemented by the selected firmware.

The sketch preserves its default seven-field status output. The explicit host
command `encoder telemetry on` enables the `ODOM1` version extension.

Pulse startup no longer discards an active sequence step when encoder progress
is missing. It raises PWM to 255 and retries the same step indefinitely, with
a motor-off exponential cooldown that caps at 10 seconds. A separate progress
watchdog also detects stalls after a step has initially begun moving. This
cannot force a physically jammed motor to move; emergency STOP, host-heartbeat
loss and obstacle pauses remain authoritative.

The MCU validates incoming pulse groups, reads one bounded serial line at a
time, services host heartbeat during active sequences, and stops an interrupted
sequence if the supervising host disappears for 500 ms. Obstacle-pause recovery
waits for new valid clear readings from the sensor or sensors that triggered
the pause.

```text
<lane> <motion> <right_cm> <left_cm> <rear_left_cm> <loop_hz> <pulse_active> ODOM1 <cumulative_signed_pulses> <raw_segment_count> <servo_command> <epoch> <front_valid> <front_sample_seq> <front_age_ms> <rear_left_valid> <rear_left_sample_seq> <rear_left_age_ms>
```

Example legacy line remains exactly `R F 25 -1 30 1000 0`. The right field is
the physically connected forward range sensor; left is disconnected; side is
mounted rear-left. A validity bit plus sequence/measurement age distinguishes
a fresh positive range from repeated old data or no echo. A no-echo result is
invalid, never clear space.

`ODOM1` uses the custom single-channel `Encoder.h` falling-edge pulse counter.
There is no direction sensing. The separate signed cumulative estimate uses
the motor direction commanded at synchronization boundaries, while the raw
counter continues to reset for existing pulse-segment completion/pause logic.
Coast, reversal delays, slip, missed events, counter overflow, and motion while
host telemetry is lost remain uncertainty; host reconnection starts a mapped
trajectory gap.

`lane adaptive <1..34 cm>` is explicit and acknowledged only while stopped,
with an empty pulse queue and legacy lane state inactive. It disables automatic
EEPROM lane sequences without writing EEPROM. While active, host motor/servo
setpoints are accepted, legacy pulse macros/config/save and lane-auto ownership
are rejected, the ordinary 35 cm legacy stop is bypassed, and the configured
front/right emergency threshold remains Arduino-enforced. The MCU stops on
front sample invalidity/staleness and on a 500 ms missing heartbeat; watchdog or
emergency latches reject subsequent speed commands until explicit safe release
conditions hold. Force stop remains authoritative.

The servo neutral is 95 degrees. The 4 cm example emergency limit is not a
verified physical stopping distance. No passage is declared clear from the
disconnected left sensor or the rear-left sensor.

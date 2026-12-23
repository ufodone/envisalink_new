import json
import logging
import re
import time

from .const import (
    PROTOCOL_DEBUG,
    STATE_CHANGE_PARTITION,
    STATE_CHANGE_REALTIME_CID,
    STATE_CHANGE_ZONE,
    STATE_CHANGE_ZONE_BYPASS,
)
from .envisalink_base_client import EnvisalinkClient
from .honeywell_envisalinkdefs import (
    Beep_Flags,
    IconLED_Flags,
    evl_ArmDisarm_CIDs,
    evl_CID_Events,
    evl_CID_Qualifiers,
    evl_Commands,
    evl_PanicTypes,
    evl_ResponseTypes,
    evl_TPI_Response_Codes,
    evl_Virtual_Keypad_How_To_Beep,
)

_LOGGER = logging.getLogger(__name__)

# A TPI frame header: the sentinel, a two-hex-digit code, then a comma. Used to resync
# after the EVL drops the tail (and '$' terminator) of a frame. A bare '%' or '^' in
# keypad alpha text does not match, so it is never split.
_FRAME_HEADER = re.compile(r'[%^][0-9A-Fa-f]{2},')


class HoneywellClient(EnvisalinkClient):
    """Represents a honeywell alarm client."""

    def __init__(self, panel):
        super().__init__(panel)
        self._zoneTimers = {}
        self._programmingPartitions = set()
        self._bypassedZonePartitions = {}
        self._evl_ResponseTypes = evl_ResponseTypes
        self._evl_TPI_Response_Codes = evl_TPI_Response_Codes

    def detect(prompt):
        """Given the initial connection data, determine if this is a Honeywell panel."""
        return prompt == "Login:"

    async def keep_alive(self):
        await self.queue_command(evl_Commands["KeepAlive"], "")

    async def send_command(self, code, data, logData=None):
        """Send a command in the proper honeywell format."""
        output= f"^{code},{{data}}$"
        to_send = output.format(data = data)
        log = output.format(data = logData) if logData else to_send
        await self.send_data(to_send, log)

    async def dump_zone_timers(self):
        """Send a command to dump out the zone timers."""
        await self.queue_command(evl_Commands["DumpZoneTimers"], "")

    async def queue_keypresses_to_partition(self, partitionNumber, keypresses, logData):
        commands = []
        for idx, char in enumerate(keypresses):
            log = data = f"{partitionNumber},{char}"
            if logData:
                log = f"{partitionNumber},{logData[idx]}"

            commands.append(
                {
                    "cmd": evl_Commands["PartitionKeypress"],
                    "data": data,
                    "log": log,
                }
            )

        # Queue up all the keypresses together to ensure an unrelated command cannot
        # be inserted in the middle.
        await self.queue_commands(commands)

    async def keypresses_to_partition(self, partitionNumber, keypresses):
        """Send keypresses to a particular partition."""
        await self.queue_keypresses_to_partition(partitionNumber, keypresses, None)

    async def arm_stay_partition(self, code, partitionNumber):
        """Public method to arm/stay a partition."""
        if not code:
            # No code given, so use Honeywell quick-arm. On the keypad, # stands in for
            # the user code, so "#3" is the same as entering <code> + 3 (Stay).
            # This only works if quick-arm is enabled in the panel's programming
            # (field *21 on VISTA panels); otherwise the panel ignores it.
            await self.queue_keypresses_to_partition(partitionNumber, "#3", "#3")
            return
        await self.queue_keypresses_to_partition(
            partitionNumber,
            code + "3",
            ("*" * len(code)) + "3",
        )

    async def arm_away_partition(self, code, partitionNumber):
        """Public method to arm/away a partition."""
        if not code:
            # No code given, so use Honeywell quick-arm. On the keypad, # stands in for
            # the user code, so "#2" is the same as entering <code> + 2 (Away).
            # This only works if quick-arm is enabled in the panel's programming
            # (field *21 on VISTA panels); otherwise the panel ignores it.
            await self.queue_keypresses_to_partition(partitionNumber, "#2", "#2")
            return
        await self.queue_keypresses_to_partition(
            partitionNumber,
            code + "2",
            ("*" * len(code)) + "2",
        )

    async def arm_max_partition(self, code, partitionNumber):
        """Public method to arm/max a partition."""
        await self.queue_keypresses_to_partition(
            partitionNumber,
            code + "4",
            ("*" * len(code)) + "4",
        )

    async def arm_night_partition(self, code, partitionNumber, mode=None):
        """Public method to arm/max a partition."""
        mode_keys = "33"
        if mode is not None:
            mode_keys = mode
        if not code:
            # No code given, so use Honeywell quick-arm: # stands in for the user code,
            # so "#33" (Night) or "#7" (Instant) is the same as <code> + those keys.
            # Like arm stay/away, this needs quick-arm enabled in the panel's programming.
            quick_keys = "#" + mode_keys
            await self.queue_keypresses_to_partition(partitionNumber, quick_keys, quick_keys)
            return
        await self.queue_keypresses_to_partition(
            partitionNumber,
            code + mode_keys,
            ("*" * len(code)) + mode_keys,
        )

    async def disarm_partition(self, code, partitionNumber):
        """Public method to disarm a partition."""
        if not code:
            # The panel can't disarm without a code, so don't send anything.
            _LOGGER.error("Unable to disarm partition %s: no code was given.", partitionNumber)
            return
        await self.queue_keypresses_to_partition(
            partitionNumber,
            code + "1",
            ("*" * len(code)) + "1",
        )

    async def panic_alarm(self, panicType):
        """Public method to raise a panic alarm."""
        await self.keypresses_to_partition(1, evl_PanicTypes[panicType])

    async def toggle_chime(self, code):
        """Public method to toggle the door chime."""
        if not code:
            # Honeywell needs <code> + 9 to toggle chime, so don't send anything.
            _LOGGER.error("Unable to toggle chime: no code was given.")
            return
        # Hide the code in the log, like the arm and disarm commands do.
        await self.queue_keypresses_to_partition(1, code + "9", ("*" * len(code)) + "9")

    def _parse_frames(self, raw_input: str) -> (list, str):
        frames = []
        login_frame = not self._loggedin
        if not self._loggedin:
            # Not logged in yet so treat the first part of the payload as a login handshake message.
            frame_end = raw_input.find('\r\n')
            if frame_end == -1:
                # Haven't got a full login response yet
                return ([], raw_input)
            # Extract the login response and then let normal frame parsing process the rest
            frames.append(raw_input[:frame_end])
            raw_input = raw_input[frame_end+2:]

        frames.extend(raw_input.split('$'))
        unprocessed_data = frames.pop()

        for frame_idx in range(len(frames)):
            frame = frames[frame_idx]

            # Drop any characters preceding the frame start sentinel (% or ^).
            for idx in range(len(frame)):
                if frame[idx] in '%^':
                    frames[frame_idx] = frame[idx:]
                    break

        # The EVL occasionally drops the tail of a frame, '$' included, at the end of a
        # burst, so the next frame arrives glued onto the truncated one. Split each segment
        # again at every frame header that is not at its start and keep only the last
        # piece; the earlier pieces are truncated and their fields cannot be trusted. The
        # login handshake line is left alone.
        resynced = []
        for frame_idx, frame in enumerate(frames):
            if login_frame and frame_idx == 0:
                resynced.append(frame)
                continue
            starts = [m.start() for m in _FRAME_HEADER.finditer(frame) if m.start() > 0]
            for begin, end in zip([0] + starts, starts):
                _LOGGER.warning(
                    "Discarding truncated frame from the envisalink: %r", frame[begin:end]
                )
            resynced.append(frame[starts[-1]:] if starts else frame)
        frames = resynced

        _LOGGER.log(PROTOCOL_DEBUG, "FR < %r / %r", frames, unprocessed_data)
        return (frames, unprocessed_data)

    def parseHandler(self, rawInput):
        """When the envisalink contacts us- parse out which command and data."""

        frames, unprocessed_data = self._parse_frames(rawInput)

        commands = []
        for frame_idx in range(len(frames)):
            cmd = {}

            frame = frames[frame_idx]
            if not self._loggedin and frame_idx == 0:
                # assume it is login info
                code = frame
                cmd["code"] = code
                cmd["data"] = ""
            elif len(frame) >= 4 and frame[3] == ',': # Leading frame characters must be %xx, or ^xx,
                code = frame[:3]
                cmd["code"] = code
                cmd["data"] = frame[4:]
                _LOGGER.debug(str.format("Code:{0} Data:{1}", code, cmd["data"]))
            else:
                _LOGGER.warning("Ignoring invalid frame received from the envisalink: '%s'", frame)
                continue

            try:
                cmd["handler"] = "handle_%s" % self._evl_ResponseTypes[code]["handler"]
                cmd["state_change"] = self._evl_ResponseTypes[code].get("state_change", False)
                commands.append(cmd)
            except KeyError:
                _LOGGER.debug(str.format("No handler defined in config for {0}, skipping...", code))

        return (commands, unprocessed_data)

    def handle_login(self, code, data):
        """When the envisalink asks us for our password- send it."""
        self.create_internal_task(self.queue_login_response(), name="queue_login_response")

    async def queue_login_response(self):
        await self.send_data(self._alarmPanel.password)

    def handle_command_response(self, code, data):
        """Handle the envisalink's initial response to our commands."""
        if data in self._evl_TPI_Response_Codes:
            responseInfo = self._evl_TPI_Response_Codes[data]
            _LOGGER.debug("Envisalink response: " + responseInfo["msg"])
            if data == "00":
                self.command_succeeded(code[1:])
            else:
                _LOGGER.error(
                    "error sending command to envisalink.  Response was: " + responseInfo["msg"]
                )
                self.command_failed(retry=responseInfo["retry"])
        else:
            _LOGGER.error(str.format("Unrecognized response code ({0}) received", data))
            self.command_failed(retry=False)

    def handle_keypad_update(self, code, data):
        """Handle the response to when the envisalink sends keypad updates our way."""
        partition_updates = []
        zone_updates = []
        bypass_updates = []

        now = time.time()

        dataList = data.split(",")
        # Custom messages and alpha fields might contain unescaped commas, so we'll recombine them:
        if len(dataList) > 5:
            dataList[4] = ",".join(dataList[4:])
            del dataList[5:]
        # make sure data is in format we expect, current TPI seems to send bad data every so often
        # TODO: Make this a regex...
        if "%" in data:
            _LOGGER.error("Data format invalid from Envisalink, ignoring...")
            return

        partitionNumber = int(dataList[0])
        if not (partitionNumber in self._zoneTimers.keys()):
            self._zoneTimers[partitionNumber] = {}
        partition_updates.append(partitionNumber)
        flags = IconLED_Flags()
        flags.asShort = int(dataList[1], 16)
        try:
            user_zone_field = int(dataList[2])
        except ValueError:
            user_zone_field = None
        beep_field = Beep_Flags()
        beep_field.asByte = int(dataList[3], 16)
        beep = evl_Virtual_Keypad_How_To_Beep.get(beep_field.beeps, "unknown")
        armed_night = bool(beep_field.armed_night)
        alpha = dataList[4]

        # On the captured Honeywell/EVL firmware, bit 6 is asserted throughout
        # installer programming (0040/0840/0C40), including numeric-only prompts.
        # The numeric field is programming data here, not a faulted zone. Do not
        # infer alarm, battery, bypass or zone status from these display frames.
        if flags.not_used1:
            self._programmingPartitions.add(partitionNumber)
            self._alarmPanel.alarm_state["partition"][partitionNumber]["status"].update(
                {"alpha": alpha, "beep": beep, "programming": True}
            )
            return {STATE_CHANGE_PARTITION: partition_updates}

        if partitionNumber in self._programmingPartitions:
            self._programmingPartitions.remove(partitionNumber)
            # Resume the normal fault-message cycle with a fresh timer budget.
            # Preserve known openings until genuine normal reports reconcile them.
            for timer in self._zoneTimers[partitionNumber]:
                self._zoneTimers[partitionNumber][timer] = 1
        self._alarmPanel.alarm_state["partition"][partitionNumber]["status"][
            "programming"
        ] = False

        partition_status = HoneywellClient.get_partition_state(flags, alpha)
        zone_code = HoneywellClient.get_zone_report_type(flags, alpha)
        prior_ready = self._alarmPanel.alarm_state["partition"][partitionNumber]["status"]["ready"]

        # Honeywell keeps the armed_away/armed_stay LED flag asserted during the
        # exit-delay countdown ("You may exit now"), which made HA jump straight to
        # ARMED_AWAY/ARMED_HOME and skip the ARMING state entirely. get_partition_state()
        # already detects the countdown as "arming"; surface that as the exit_delay
        # flag and withhold armed_away/armed_stay until the countdown finishes -- the
        # same status-dict contract the DSC handler uses (armed_* False + exit_delay
        # True while arming). Disarm during the countdown is unaffected (separate
        # command path) and correctly reports arming -> disarmed.
        is_arming = partition_status == "arming"

        # TODO "armed_bypass" is included in the state below but just passes the bypass flag.
        # How is that used?
        self._alarmPanel.alarm_state["partition"][partitionNumber]["status"].update(
            {
                "alarm": bool(flags.alarm),
                "alarm_in_memory": bool(flags.alarm_in_memory),
                "armed_away": bool(flags.armed_away) and not is_arming,
                "ac_present": bool(flags.ac_present),
                "armed_bypass": bool(flags.bypass),
                "chime": bool(flags.chime),
                "armed_zero_entry_delay": bool(flags.armed_zero_entry_delay),
                "alarm_fire_zone": bool(flags.alarm_fire_zone),
                "trouble": bool(flags.system_trouble),
                "ready": bool(flags.ready),
                "fire": bool(flags.fire),
                "armed_stay": bool(flags.armed_stay) and not is_arming,
                "exit_delay": is_arming,
                "alpha": alpha,
                "beep": beep,
                "armed_night": armed_night,
            }
        )

        if (partition_status == "ready") and not prior_ready:
            # Clear all zones known to be in this partition
            _LOGGER.debug(f"Clear partition {partitionNumber}")
            for z in list(self._zoneTimers[partitionNumber]):
                _LOGGER.debug(f"Timer {z} :: {self._zoneTimers[partitionNumber][z]} Closing")
                timer = str.split(z, "|")
                zone_updates.append(int(timer[0]))
                if timer[1] == "state":
                    self._alarmPanel.alarm_state["zone"][int(timer[0])]["status"].update(
                        {"open": False, "fault": False}
                    )
                self._zoneTimers[partitionNumber].pop(z)

        if not bool(flags.bypass):
            # Clear only bypasses reported by this partition. A different
            # partition may still have active bypasses. Also reconcile repeated
            # no-bypass reports rather than relying solely on an LED transition.
            for zone, partition in list(self._bypassedZonePartitions.items()):
                if partition == partitionNumber:
                    zone_info = self._alarmPanel.alarm_state["zone"][zone]
                    if zone_info["bypassed"]:
                        zone_info["bypassed"] = False
                        bypass_updates.append(zone)
                    del self._bypassedZonePartitions[zone]

        if flags.not_used2 and flags.not_used3:
            # Keypad update is giving partition status. Battery report applies to system battery
            _LOGGER.debug(
                f"Keypad update is giving partition {partitionNumber} status. "
                f"Partition: {partition_status} Zonecode: {zone_code}"
            )
            self._alarmPanel.alarm_state["partition"][partitionNumber]["status"].update(
                {"bat_trouble": bool(flags.low_battery)}
            )

        elif (partition_status == "arming") and (zone_code == "notready"):
            # Keypad is counting down. Nothing to do
            # TODO Add entry_delay to %00 update handler
            _LOGGER.debug(f"Keypad is counting down to arm partition {partitionNumber}.")

        elif user_zone_field is not None:
            # Keypad is giving zone status. Update zone status and check zone timers
            _LOGGER.debug(f"Keypad is giving zone status for partition {partitionNumber}.")

            # Increment all existing zone timers by 1
            for z in self._zoneTimers[partitionNumber]:
                self._zoneTimers[partitionNumber][z] += 1

            # Add a zone timer (if needed) of the appropriate type and update zone status
            if zone_code in ["battery", "tamper"]:
                # Battery or tamper report for a wireless zone. These are added to the keypad
                # update queue separate from state changes, so need their own zone timers.
                self._zoneTimers[partitionNumber][f"{user_zone_field}|{zone_code}"] = 1
            elif zone_code == "bypass":
                # Remember the reporting partition so its no-bypass LED update
                # can clear these flags without affecting other partitions.
                self._bypassedZonePartitions[user_zone_field] = partitionNumber
                self._alarmPanel.alarm_state["zone"][user_zone_field]["bypassed"] = True
                bypass_updates.append(user_zone_field)
            elif zone_code in ["alarm", "alarmcleared", "notready"]:
                # Zone is open

                # Only update the last_fault time if the zone transitioned to a faulted state
                current_status = self._alarmPanel.alarm_state["zone"][user_zone_field]["status"]
                if not current_status["open"] and not current_status["fault"]:
                    _LOGGER.debug(f"Setting last fault for {user_zone_field}: {now}")
                    self._alarmPanel.alarm_state["zone"][user_zone_field]["last_fault"] = now

                self._alarmPanel.alarm_state["zone"][user_zone_field]["status"].update(
                    {"open": True, "fault": True}
                )
                self._zoneTimers[partitionNumber][f"{user_zone_field}|state"] = 1
                zone_updates.append(user_zone_field)

            # Check and kill any overdue timers
            active_timers = len(self._zoneTimers[partitionNumber])
            # TODO Is this the right margin to add?
            max_timer = round(active_timers * 2 + 2, 0)
            for z in list(self._zoneTimers[partitionNumber]):
                if self._zoneTimers[partitionNumber][z] > max_timer:
                    _LOGGER.debug(f"Timer {z} :: {self._zoneTimers[partitionNumber][z]} Closing")
                    timer = str.split(z, "|")
                    zone_updates.append(int(timer[0]))
                    if timer[1] == "state":
                        self._alarmPanel.alarm_state["zone"][int(timer[0])]["status"].update(
                            {"open": False, "fault": False}
                        )
                    # else:
                    # TODO Clear tamper/battery status
                    self._zoneTimers[partitionNumber].pop(z)
                else:
                    _LOGGER.debug(f"Timer {z} :: {self._zoneTimers[partitionNumber][z]}")
            _LOGGER.debug(f"There are ({active_timers}) active timers")

        _LOGGER.debug(
            json.dumps(self._alarmPanel.alarm_state["partition"][partitionNumber]["status"])
        )
        results = {}
        if partition_updates:
            results[STATE_CHANGE_PARTITION] = partition_updates
        if zone_updates:
            results[STATE_CHANGE_ZONE] = zone_updates
        if bypass_updates:
            results[STATE_CHANGE_ZONE_BYPASS] = bypass_updates
        return results

    def handle_zone_state_change(self, code, data):
        """Handle when the envisalink sends us a zone change."""
        return None

    def handle_partition_state_change(self, code, data):
        """Handle when the envisalink sends us a partition change."""
        return None

    def handle_realtime_cid_event(self, code, data):
        """Handle when the envisalink sends us an alarm arm/disarm/trigger."""
        partition_updates = None
        eventTypeInt = int(data[0])
        eventType = evl_CID_Qualifiers.get(eventTypeInt)
        cidEventInt = int(data[1:4])
        cidEvent = evl_CID_Events.get(cidEventInt)
        if not eventType or not cidEvent:
            _LOGGER.warning("Realtime CID event received with unrecognized data: qualifier=%d cid=%d",
                eventTypeInt, cidEventInt)
            return None

        partitionNumber = int(data[4:6])
        zoneOrUser = int(data[6:9])
        if cidEventInt in evl_ArmDisarm_CIDs:
            if eventTypeInt == 1:
                self._alarmPanel.alarm_state["partition"][partitionNumber]["status"].update(
                    {"last_disarmed_by_user": zoneOrUser}
                )
                partition_updates = [partitionNumber]
            if eventTypeInt == 3:
                self._alarmPanel.alarm_state["partition"][partitionNumber]["status"].update(
                    {"last_armed_by_user": zoneOrUser}
                )
                partition_updates = [partitionNumber]

        _LOGGER.debug("Event Type is " + eventType)
        _LOGGER.debug("CID Type is " + cidEvent["type"])
        _LOGGER.debug("CID Description is " + cidEvent["label"])
        _LOGGER.debug("Partition is " + str(partitionNumber))
        _LOGGER.debug(cidEvent["type"] + " value is " + str(zoneOrUser))

        event = {
            "Qualifier": eventTypeInt,
            "Qualifier Label": eventType,
            "Contact ID": cidEventInt,
            "Partition": partitionNumber,
            "Label": cidEvent["label"],
            cidEvent["type"].capitalize(): zoneOrUser,
        }

        results = {STATE_CHANGE_REALTIME_CID: [event]}
        if partition_updates:
            results[STATE_CHANGE_PARTITION] = partition_updates
        return results

    def handle_zone_timer_dump(self, code, data):
        # Dumps contain no partition identifiers and the EVL's zone inference is
        # unreliable during programming. Preserve both status and last-fault times
        # until all observed programming sessions have ended.
        if self._programmingPartitions:
            return {}
        return super().handle_zone_timer_dump(code, data)

    def is_zone_open_from_zonedump(self, zone, ticks) -> bool:
        now = time.time()
        last_zone_dump = now - self._alarmPanel.zone_timer_interval
        last_update = self._alarmPanel.alarm_state["zone"][zone]["updated"]

        if last_zone_dump < last_update:
            # This zone has been explicitly updated since the last zone timer dump so honor
            # its current state
            return self._alarmPanel.alarm_state["zone"][zone]["status"]["open"]

        # The envisalink never seems to report back exactly 0 seconds for an open zone.
        # It always seems to be 1-3 ticks.  So 3 ticks or less will be considered open.
        return ticks <= 3

    def get_partition_state(flags, alpha):
        if bool(flags.alarm) or bool(flags.alarm_fire_zone) or bool(flags.fire):
            return "alarm"
        elif bool(flags.alarm_in_memory):
            return "alarmcleared"
        elif alpha.find("You may exit now") != -1:
            return "arming"
        elif alpha.find("May Exit Now") != -1:
            return "arming"
        elif bool(flags.armed_stay) and bool(flags.armed_zero_entry_delay):
            return "armedinstant"
        elif bool(flags.armed_away) and bool(flags.armed_zero_entry_delay):
            return "armedmax"
        elif bool(flags.armed_stay):
            return "armedstay"
        elif bool(flags.armed_away):
            return "armedaway"
        elif bool(flags.ready):
            return "ready"
        elif not bool(flags.ready):
            return "notready"
        else:
            return "unknown"

    def get_zone_report_type(flags, alpha):
        if bool(flags.alarm) or bool(flags.alarm_fire_zone) or bool(flags.fire):
            return "alarm"
        elif bool(flags.alarm_in_memory):
            return "alarmcleared"
        elif bool(flags.system_trouble):
            return "tamper"
        elif bool(flags.low_battery):
            return "battery"
        elif bool(flags.bypass) and (alpha.find("BYPAS") != -1):
            return "bypass"
        elif not bool(flags.ready):
            return "notready"
        else:
            return "unknown"

    def handle_debug_info(self, code, data):
        """Handle when the envisalink sends a debug message indicating that it received
        a malformed message from the panel."""
        _LOGGER.debug(f'EVL received a malformed message from the panel; code={code} data={data}')

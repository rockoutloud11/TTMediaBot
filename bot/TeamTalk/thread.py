from __future__ import annotations
from importlib.machinery import SourceFileLoader
import logging
import os
from threading import Thread
import time
from typing import Any, Callable, Optional, Tuple, TYPE_CHECKING
from types import ModuleType


import types
import sys

from bot.TeamTalk.structs import *

if TYPE_CHECKING:
    from bot import Bot
    from bot.TeamTalk import TeamTalk


class TeamTalkThread(Thread):
    def __init__(self, bot: Bot, ttclient: TeamTalk):
        Thread.__init__(self, daemon=True)
        self.name = "TeamTalkThread"
        self.bot = bot
        self.config = ttclient.config
        self.ttclient = ttclient

    def run(self) -> None:
        self._close = False
        if self.config.event_handling.load_event_handlers:
            self.event_handlers = self.import_event_handlers()
        # One bad event or a failed call must not end this thread: with it
        # gone the bot can never reconnect and stays offline until restarted.
        while not self._close:
            try:
                self._run_loop()
            except Exception:
                logging.exception("TeamTalk thread hit an error; carrying on")
                time.sleep(1)

    def _give_up(self, message: str) -> None:
        """Out of retries: stop the whole bot (Docker starts it again) instead of leaving a dead thread."""
        logging.error(message)
        logging.shutdown()
        os._exit(1)

    def _reconnect(self) -> None:
        self.ttclient.disconnect()
        while not self._close:
            time.sleep(self.config.reconnection_timeout)
            self.ttclient.reconnect_attempt += 1
            try:
                if self.ttclient.connect():
                    return
            except Exception as e:
                logging.warning(f"Could not start connecting to the server: {e}")
            logging.warning("Reconnecting did not start; trying again")
            if (
                self.config.reconnection_attempts >= 0
                and self.ttclient.reconnect_attempt >= self.config.reconnection_attempts
            ):
                self._give_up("Connection error")

    def _run_loop(self) -> None:
        while not self._close:
            event = self.ttclient.get_event(self.ttclient.tt.getMessage())
            if event.event_type == EventType.NONE:
                continue
            elif (
                event.event_type == EventType.ERROR
                and self.ttclient.state == State.CONNECTED
            ):
                self.ttclient.errors_queue.put(event.error)
            elif (
                event.event_type == EventType.SUCCESS
                and self.ttclient.state == State.CONNECTED
            ):
                self.ttclient.event_success_queue.put(event)
            elif (
                event.event_type == EventType.USER_TEXT_MESSAGE
                and event.message.type == MessageType.User
            ):
                self.ttclient.message_queue.put(event.message)
            elif (
                event.event_type == EventType.FILE_NEW
                and event.file.username == self.config.username
                and event.file.channel.id == self.ttclient.channel.id
            ):
                self.ttclient.uploaded_files_queue.put(event.file)
            elif (
                event.event_type == EventType.CON_FAILED
                or event.event_type == EventType.CON_LOST
                or event.event_type == EventType.MYSELF_KICKED
            ):
                if event.event_type == EventType.CON_FAILED:
                    logging.warning("Connection failed")
                elif event.event_type == EventType.CON_LOST:
                    logging.warning("Server lost")
                else:
                    logging.warning("Kicked")
                self.ttclient.disconnect()
                if (
                    self.ttclient.reconnect
                    and self.ttclient.reconnect_attempt
                    < self.config.reconnection_attempts
                    or self.config.reconnection_attempts < 0
                ):
                    self._reconnect()
                else:
                    self._give_up("Connection error")
            elif event.event_type == EventType.CON_SUCCESS:
                self.ttclient.reconnect_attempt = 0
                self.ttclient.login()
            elif event.event_type == EventType.ERROR:
                if self.ttclient.flags & Flags.AUTHORIZED == Flags(0):
                    logging.warning("Login failed")
                    if (
                        self.ttclient.reconnect
                        and self.ttclient.reconnect_attempt
                        < self.config.reconnection_attempts
                        or self.config.reconnection_attempts < 0
                    ):
                        time.sleep(self.config.reconnection_timeout)
                        self.ttclient.login()
                    else:
                        self._give_up("Login error")
                else:
                    logging.warning("Failed to join channel")
                    if (
                        self.ttclient.reconnect
                        and self.ttclient.reconnect_attempt
                        < self.config.reconnection_attempts
                        or self.config.reconnection_attempts < 0
                    ):
                        time.sleep(self.config.reconnection_timeout)
                        self.ttclient.join()
                    else:
                        self._give_up("Error joining channel")
            elif event.event_type == EventType.MYSELF_LOGGEDIN:
                self.ttclient.user_account = event.user_account
                self.ttclient.reconnect_attempt = 0
                self.ttclient.join()
            elif (
                event.event_type == EventType.SUCCESS
                and self.ttclient.state == State.CONNECTING
            ):
                self.ttclient.reconnect_attempt = 0
                self.ttclient.reconnect = True
                self.ttclient.state = State.CONNECTED
                self.ttclient.change_status_text(self.ttclient.status)
            elif event.event_type == EventType.USER_LEFT:
                # Auto-return is only valid for a temporary move requested through
                # the "jc" command. Manual TeamTalk moves must never cause the bot
                # to stop playback or jump back to the configured/root channel.
                try:
                    requested_user_id = getattr(
                        self.bot, "jc_requested_by_user_id", None
                    )
                    configured_channel = getattr(
                        self.bot, "default_channel", self.config.channel
                    )

                    if requested_user_id is None:
                        logging.debug(
                            "Auto-return skipped: bot was not moved by the jc command."
                        )
                    elif event.user.id != requested_user_id:
                        logging.debug(
                            "Auto-return skipped: user %s left, but jc was requested by %s.",
                            event.user.id,
                            requested_user_id,
                        )
                    elif (
                        isinstance(configured_channel, str)
                        and not configured_channel.strip()
                    ):
                        logging.info(
                            "Auto-return skipped: no default channel is configured."
                        )
                        self.bot.jc_requested_by_user_id = None
                    else:
                        current_channel_id = self.ttclient.channel.id

                        if isinstance(configured_channel, int):
                            default_channel_id = configured_channel
                        else:
                            def _str(data):
                                if isinstance(data, str):
                                    return (
                                        bytes(data, "utf-8")
                                        if os.supports_bytes_environ
                                        else data
                                    )
                                return str(data, "utf-8")

                            default_channel_id = self.ttclient.tt.getChannelIDFromPath(
                                _str(configured_channel)
                            )

                        if default_channel_id == 0:
                            logging.warning(
                                "Auto-return skipped: configured default channel "
                                "could not be resolved: %r",
                                configured_channel,
                            )
                            self.bot.jc_requested_by_user_id = None
                        elif current_channel_id == default_channel_id:
                            self.bot.jc_requested_by_user_id = None
                        else:
                            # Issue the move first. If it fails synchronously,
                            # playback must remain untouched.
                            self.ttclient.move_user(
                                self.ttclient.user.id, default_channel_id
                            )

                            from bot.player.enums import State as PlayerState

                            if self.bot.player.state != PlayerState.Stopped:
                                self.bot.player.stop()

                            self.bot.jc_requested_by_user_id = None
                            logging.info(
                                "Auto-return triggered: jc requester left; "
                                "returning bot to configured default channel."
                            )
                except Exception as e:
                    logging.error(f"Error in auto-return logic: {e}")


            if self.config.event_handling.load_event_handlers:
                self.run_event_handler(event)

    def close(self) -> None:
        self._close = True

    def get_function_name_by_event_type(self, event_type: EventType) -> str:
        return f"on_{event_type.name.lower()}"

    def import_event_handlers(self) -> ModuleType:
        try:
            if (
                os.path.isfile(self.config.event_handling.event_handlers_file_name)
                and os.path.splitext(
                    self.config.event_handling.event_handlers_file_name
                )[1]
                == ".py"
            ):
                module = SourceFileLoader(
                    os.path.splitext(
                        self.config.event_handling.event_handlers_file_name
                    )[0],
                    self.config.event_handling.event_handlers_file_name,
                ).load_module()
            elif os.path.isdir(
                self.config.event_handling.event_handlers_file_name
            ) and "__init__.py" in os.listdir(
                self.config.event_handling.event_handlers_file_name
            ):
                module = SourceFileLoader(
                    self.config.event_handling.event_handlers_file_name,
                    self.config.event_handling.event_handlers_file_name
                    + "/__init__.py",
                ).load_module()
            else:
                logging.error(
                    "Incorrect path to event handlers. An empty module will be used"
                )
                module = types.ModuleType("event_handlers")
        except Exception as e:
            logging.error(
                "Can't load specified event handlers. Error: {}. An empty module will be used.".format(
                    e
                )
            )
            module = types.ModuleType("event_handlers")
        return module

    def parse_event(self, event: Event) -> Tuple[Any, ...]:
        if event.event_type in (
            EventType.USER_UPDATE,
            EventType.USER_JOINED,
            EventType.USER_LOGGEDIN,
            EventType.USER_LOGGEDOUT,
        ):
            return (event.user,)
        elif event.event_type == EventType.USER_LEFT:
            return (event.source, event.user)
        elif event.event_type == EventType.USER_TEXT_MESSAGE:
            return (event.message,)
        elif event.event_type in (
            EventType.CHANNEL_NEW,
            EventType.CHANNEL_UPDATE,
            EventType.CHANNEL_REMOVE,
        ):
            return (event.channel,)
        elif event.event_type in (
            EventType.FILE_NEW,
            EventType.FILE_REMOVE,
        ):
            return (event.file,)
        else:
            return (1, 2)

    def run_event_handler(self, event: Event) -> None:
        try:
            event_handler: Optional[Callable[..., None]] = getattr(
                self.event_handlers,
                self.get_function_name_by_event_type(event.event_type),
                None,
            )
            if not event_handler:
                return
            try:
                event_handler(*self.parse_event(event), self.bot)
            except Exception as e:
                print("Error in event handling {}".format(e))
        except AttributeError:
            self.event_handlers = self.import_event_handlers()
            self.run_event_handler(event)

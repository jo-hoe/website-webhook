import json
import logging

import requests

from app.command.callback_handler import CallbackHandler
from app.command.command import Command
from app.command.stateful_command import StatefulCommand
from app.config import Callback, NameValuePair


class CommandInvoker:

    def __init__(
        self,
        commands: list[Command],
        callback: Callback,
        handler: CallbackHandler,
    ) -> None:
        self.commands = commands
        self.callback = callback
        self.handler = handler
        self.cached_request = None

    def execute_all_commands(self) -> None:
        """
        Execute all commands with a strict execute/commit lifecycle.

        - Always call command.execute() first (no persistence).
        - If any command requests a callback, build and handle it.
        - Commit state only after a successful callback, or immediately if
          no callback is required.
        """
        trigger_any = self._execute_commands()

        request = self._resolve_request(trigger_any)

        if request is None:
            self._commit_all()
            logging.info("No callback required")
            return

        logging.info("Sending callback")
        if self.handler.handle(request, self.callback):
            logging.info("Callback sent successfully")
            self.cached_request = None
            self._commit_all()
        else:
            logging.error("Callback send failed, caching request")
            self.cached_request = request
            raise RuntimeError("Callback send failed")

    def _execute_commands(self) -> bool:
        """Run every command, returning True if any requests a callback."""
        trigger_any = False
        for command in self.commands:
            try:
                result = command.execute()
                trigger_any = result or trigger_any
            except Exception as ex:
                logging.error(
                    f"Command '{command.name}' failed due to exception '{ex}'. "
                    "Cancelling execution.")
                raise
        return trigger_any

    def _resolve_request(self, trigger_any: bool):
        """Pick the request to send: a fresh one, the cached one, or none."""
        if trigger_any:
            return self._build_request()
        if self.cached_request is not None:
            logging.info("Using cached request")
            return self.cached_request
        return None

    def _commit_all(self) -> None:
        """Commit pending state for every stateful command."""
        for cmd in self.commands:
            if isinstance(cmd, StatefulCommand):
                cmd.commit_state()

    def _build_request(self):
        templated_headers = self.callback.headers
        templated_body = self.callback.body

        for command in self.commands:
            templated_headers = self._template(templated_headers, command)
            templated_body = self._template(templated_body, command)

        data = {body.name: body.value for body in templated_body}
        headers = {header.name: header.value for header in templated_headers}

        return requests.Request(
            method=self.callback.method.upper(),
            url=self.callback.url,
            headers=headers,
            data=json.dumps(data),
        ).prepare()

    def _template(
        self, input: list[NameValuePair], command: Command
    ) -> list[NameValuePair]:
        return [
            NameValuePair(
                name=element.name,
                value=command.replace_placeholder(element.value),
            )
            for element in input
        ]

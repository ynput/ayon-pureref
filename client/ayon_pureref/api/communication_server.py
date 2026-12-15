from __future__ import annotations

import asyncio
import collections
import logging
import os
import platform
import socket
import subprocess
import threading
import time
from contextlib import closing

from aiohttp import web
from aiohttp_json_rpc import JsonRpc
from ayon_core.lib import emit_event

log = logging.getLogger(__name__)
log.setLevel(logging.DEBUG)


class CommunicationWrapper:
    """Global holder for the active host communicator instance."""

    communicator = None
    log = logging.getLogger("CommunicationWrapper")

    @classmethod
    def create_qt_communicator(cls, *args, **kwargs):
        """Create communicator for Artist usage."""
        communicator = QtCommunicator(*args, **kwargs)
        cls.set_communicator(communicator)
        return communicator

    @classmethod
    def set_communicator(cls, communicator: BaseCommunicator):
        if not cls.communicator:
            cls.communicator = communicator
        else:
            cls.log.warning("Communicator was set multiple times.")

    @classmethod
    def execute_command(cls, command):
        """Execute passed command in PureRef."""
        if not cls.communicator:
            return None
        return cls.communicator.execute_command(command)


class WebSocketServer:
    """Threaded aiohttp WebSocket server hosting JSON-RPC routes."""

    def __init__(self):
        self.client = None
        self.loop = asyncio.new_event_loop()
        self.app = web.Application()
        self.port = self.find_free_port()
        self.websocket_thread = WebsocketServerThread(
            self, self.port, loop=self.loop
        )

    @property
    def server_is_running(self):
        return self.websocket_thread.server_is_running

    def add_route(self, *args, **kwargs):
        self.app.router.add_route(*args, **kwargs)

    @staticmethod
    def find_free_port():
        with closing(
            socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ) as sock:
            sock.bind(("", 0))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            port = sock.getsockname()[1]
        return port

    def get_port(self):
        return self.port

    def start(self, timeout: float = 10.0) -> bool:
        self.websocket_thread.start()
        return self.websocket_thread.wait_started(timeout=timeout)

    def stop(self, timeout: float = 5.0):
        try:
            if self.websocket_thread.is_running:
                log.debug("Stopping websocket server")
                self.websocket_thread.stop()
                if (
                    self.websocket_thread.is_alive()
                    and threading.current_thread()
                    is not self.websocket_thread
                ):
                    self.websocket_thread.join(timeout=timeout)
        except Exception:
            log.warning(
                "Error has happened during Killing websocket server",
                exc_info=True,
            )


class WebsocketServerThread(threading.Thread):
    """Listener thread running an asyncio event loop for RPC requests."""

    def __init__(self, module, port, loop):
        super().__init__(daemon=True)
        self.is_running = False
        self.server_is_running = False
        self.port = port
        self.module = module
        self.loop = loop
        self.runner = None
        self.site = None
        self._started_event = threading.Event()
        self._stop_event = None

    def wait_started(self, timeout: float = 10.0) -> bool:
        return self._started_event.wait(timeout=timeout)

    def run(self):
        self.is_running = True
        asyncio.set_event_loop(self.loop)

        try:
            log.debug("Starting websocket server")
            self.loop.run_until_complete(self._serve())
        except Exception:
            log.warning(
                "Websocket Server service has failed", exc_info=True
            )
        finally:
            self.server_is_running = False
            self.is_running = False
            self._started_event.set()
            if not self.loop.is_closed():
                self.loop.close()

        log.info("Websocket server stopped")

    async def _serve(self):
        self._stop_event = asyncio.Event()
        if not self.is_running:
            self._stop_event.set()

        await self.start_server()
        log.info(
            f'Running Websocket server on URL: "ws://localhost:{self.port}"'
        )
        self.server_is_running = True
        self._started_event.set()

        await self._stop_event.wait()
        await self._cleanup()

    async def start_server(self):
        """Start runner and TCP site."""
        self.runner = web.AppRunner(self.module.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "localhost", self.port)
        await self.site.start()

    def stop(self):
        """Signal the asyncio server loop to shut down."""
        self.is_running = False
        if not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._signal_stop)

    def _signal_stop(self):
        if self._stop_event is not None:
            self._stop_event.set()

    async def _cleanup(self):
        log.debug("Shutting down websocket server")
        if self.site is not None:
            await self.site.stop()
        if self.runner is not None:
            await self.runner.cleanup()

        current = asyncio.current_task()
        tasks = [
            task for task in asyncio.all_tasks() if task is not current
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.loop.shutdown_asyncgens()


class BasePureRefRpc(JsonRpc):
    """Base JSON-RPC handler for PureRef."""

    def __init__(self, communication_obj, route_name="", **kwargs):
        super().__init__(**kwargs)
        self.route_name = route_name
        self.communication_obj = communication_obj


class QtPureRefRpc(BasePureRefRpc):
    """JSON-RPC routes forwarding tool triggers to the Qt main thread."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        from ayon_core.tools.utils import host_tools

        self.tools_helper = host_tools.HostToolsHelper()

        route_name = self.route_name
        self.add_methods(
            (route_name, self.workfiles_tool),
            (route_name, self.loader_tool),
            (route_name, self.publish_tool),
        )

    def _trigger_tool(self, tool_label: str, callback):
        log.info(f"Triggering {tool_label}")
        item = MainThreadItem(callback)
        self.communication_obj.execute_in_main_thread(item, wait=False)

    async def workfiles_tool(self):
        self._trigger_tool("Workfile tool", self.tools_helper.show_workfiles)

    async def loader_tool(self):
        self._trigger_tool("Loader tool", self.tools_helper.show_loader)

    async def publish_tool(self):
        self._trigger_tool(
            "Publish tool", self.tools_helper.show_publisher_tool
        )


class MainThreadItem:
    """Callable wrapper scheduled onto the Qt main thread."""

    not_set = object()

    def __init__(self, callback, *args, **kwargs):
        self.done = False
        self.exception = self.not_set
        self.result = self.not_set
        self.callback = callback
        self.args = args
        self.kwargs = kwargs
        self._done_event = threading.Event()

    def execute(self):
        """Execute callback on the main thread and record result or error."""
        log.debug("Executing process in main thread")
        if self.done:
            log.warning("- item is already processed")
            return

        log.info(f"Running callback: {self.callback}")
        try:
            self.result = self.callback(*self.args, **self.kwargs)
        except Exception as exc:
            self.exception = exc
        finally:
            self.done = True
            self._done_event.set()

    def wait(self):
        """Wait for callback execution on the main thread."""
        self._done_event.wait()
        if self.exception is self.not_set:
            return self.result
        raise self.exception


class BaseCommunicator:
    """Manages the PureRef subprocess and local WebSocket RPC server."""

    def __init__(self):
        self.process = None
        self.websocket_server = None
        self.websocket_rpc = None
        self.exit_code = None
        self._exited = False

    @property
    def server_is_running(self):
        if self.websocket_server is None:
            return False
        return self.websocket_server.server_is_running

    def _launch_pureref(self, launch_args):
        env = os.environ.copy()
        kwargs = {"env": env}
        if platform.system().lower() == "windows":
            kwargs["creationflags"] = (
                subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NEW_PROCESS_GROUP
            )
        self.process = subprocess.Popen(launch_args, **kwargs)

    def _create_routes(self):
        self.websocket_rpc = BasePureRefRpc(self)
        self.websocket_server.add_route(
            "*", "/", self.websocket_rpc.handle_request
        )

    def _start_webserver(self):
        if not self.websocket_server.start():
            raise RuntimeError("Timed out starting websocket server")

    def _stop_webserver(self):
        if self.websocket_server is not None:
            self.websocket_server.stop()

    def _exit(self, exit_code=None):
        if exit_code is not None:
            self.exit_code = exit_code
        elif self.exit_code is None:
            self.exit_code = 0

        if self._exited:
            return
        self._exited = True

        emit_event("application.exit")
        self._stop_webserver()

    def stop(self):
        """Stop communication and websocket server."""
        log.info("Stopping communication")
        self._exit()

    def launch(self, launch_args, host):
        """Start the websocket server and launch PureRef."""
        log.info("Launching PureRef")
        self.websocket_server = WebSocketServer()
        self._create_routes()

        ws_url = f"ws://localhost:{self.websocket_server.port}"
        os.environ["WEBSOCKET_URL"] = ws_url
        log.info(f"Added request handler for url: {ws_url}")

        self._start_webserver()
        self._launch_pureref(launch_args)

        if self.process.poll() is not None:
            log.debug("Host process is not alive. Exiting")
            self._exit(1)
            return

        self._on_client_connect(host)
        emit_event("application.launched")

    def _on_client_connect(self, host):
        time.sleep(5)
        host.show_tools_dialog()

    def execute_command(self, command: list) -> None:
        """Execute passed command in PureRef.

        Args:
            command (list): List of command arguments to execute in PureRef.
        """
        pureref_exe = os.environ["PUREREF_EXE"]
        subprocess.run([pureref_exe, *command], timeout=100, check=False)


class QtCommunicator(BaseCommunicator):
    """Communicator dispatching RPC tool actions via a Qt callback queue."""

    def __init__(self, qt_app):
        super().__init__()
        self.callback_queue = collections.deque()
        self.qt_app = qt_app

    def _create_routes(self):
        self.websocket_rpc = QtPureRefRpc(self)
        self.websocket_server.add_route(
            "*", "/", self.websocket_rpc.handle_request
        )

    def execute_in_main_thread(self, main_thread_item, wait=True):
        """Add `MainThreadItem` to callback queue and wait for result."""
        self.callback_queue.append(main_thread_item)
        if wait:
            return main_thread_item.wait()
        return None

    def main_thread_listen(self) -> MainThreadItem | None:
        """Get next `MainThreadItem` from queue on the main thread."""
        if self.process.poll() is not None:
            self._exit()
            return None

        if self.callback_queue:
            return self.callback_queue.popleft()
        return None

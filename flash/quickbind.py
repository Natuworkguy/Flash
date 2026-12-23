"""A web server that starts without looking its own name up.

Python's own asks the network for the name of the address it listens on,
which on some computers, Macs most of all, takes many seconds. Nothing
here uses that name.
"""

from __future__ import annotations

import socketserver
from http.server import ThreadingHTTPServer


class QuickServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = int(self.server_address[1])

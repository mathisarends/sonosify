import functools
import logging
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from typing import Any, NamedTuple, override

from .media import HostedAudio, StreamedAudio
from .models import ClipContentType

logger = logging.getLogger(__name__)

_FILE_EXTENSIONS = {ClipContentType.MPEG: ".mp3", ClipContentType.WAV: ".wav"}


class _Header(NamedTuple):
    name: str
    value: str


class _LocalHTTPServer(ThreadingHTTPServer):
    @override
    def server_bind(self) -> None:
        TCPServer.server_bind(self)
        host, port, *_ = self.server_address
        self.server_name = str(host)
        self.server_port = port


class _ClipRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def __init__(
        self,
        *connection: Any,
        clips: dict[str, HostedAudio | StreamedAudio],
        lock: threading.Lock,
    ) -> None:
        self._clips = clips
        self._lock = lock
        super().__init__(*connection)

    def do_HEAD(self) -> None:
        clip = self._lookup()
        if clip is None:
            self.send_error(404)
        elif isinstance(clip, HostedAudio):
            self._send_headers(clip, _content_length(clip))
        else:
            self._send_headers(clip)

    def do_GET(self) -> None:
        clip = self._lookup()
        if clip is None:
            self.send_error(404)
        elif isinstance(clip, HostedAudio):
            clip.record_request_threadsafe()
            self._serve(clip)
        elif clip.record_request_threadsafe():
            self._stream(clip)
        else:
            self.send_error(409, "audio stream already requested")

    def log_message(self, format: str, *args: object) -> None:
        logger.debug("Sonos HTTP %s - %s", self.address_string(), format % args)

    def _token(self) -> str:
        return self.path.lstrip("/")

    def _lookup(self) -> HostedAudio | StreamedAudio | None:
        with self._lock:
            return self._clips.get(self._token())

    def _send_headers(
        self, clip: HostedAudio | StreamedAudio, *framing: _Header
    ) -> None:
        self.send_response(200)
        self.send_header("Content-Type", clip.content_type)
        for header in framing:
            self.send_header(header.name, header.value)
        self.send_header("Accept-Ranges", "none")
        self.end_headers()

    def _serve(self, hosted: HostedAudio) -> None:
        self._send_headers(hosted, _content_length(hosted))
        try:
            self.wfile.write(hosted.audio)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return
        hosted.mark_fetched_threadsafe()
        with self._lock:
            self._clips.pop(self._token(), None)

    def _stream(self, streamed: StreamedAudio) -> None:
        self._send_headers(streamed, _Header("Transfer-Encoding", "chunked"))
        streamed.mark_headers_sent_threadsafe()
        try:
            for chunk in streamed.iter_chunks():
                size = f"{len(chunk):X}\r\n".encode("ascii")
                self.wfile.write(size + chunk + b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            streamed.mark_disconnected_threadsafe()
        finally:
            if streamed.closed:
                self.close_connection = True


class AudioClipServer:
    def __init__(self, host: str = "0.0.0.0", port: int = 0) -> None:
        self._clips: dict[str, HostedAudio | StreamedAudio] = {}
        self._lock = threading.Lock()
        handler = functools.partial(
            _ClipRequestHandler, clips=self._clips, lock=self._lock
        )
        self._server = _LocalHTTPServer((host, port), handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="sonosify-audio-clip-http",
            daemon=True,
        )
        self._thread.start()

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def add(self, clip: HostedAudio | StreamedAudio) -> str:
        token = f"{uuid.uuid4().hex}{_FILE_EXTENSIONS[clip.content_type]}"
        with self._lock:
            self._clips[token] = clip
        return token

    def remove(self, token: str) -> None:
        with self._lock:
            clip = self._clips.pop(token, None)
        if isinstance(clip, StreamedAudio):
            clip.close()

    def close(self) -> None:
        with self._lock:
            streams = [
                clip for clip in self._clips.values() if isinstance(clip, StreamedAudio)
            ]
        for stream in streams:
            stream.close()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
        with self._lock:
            self._clips.clear()


def _content_length(clip: HostedAudio) -> _Header:
    return _Header("Content-Length", str(len(clip.audio)))

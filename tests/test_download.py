from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from pipeline.config import DATASETS
from pipeline.download import fetch

D = DATASETS[0]


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "server"
    folder.mkdir()

    class Handler(SimpleHTTPRequestHandler):
        extra_length = 0

        def do_GET(self):
            body = (folder / self.path.strip("/")).read_bytes()
            self.send_response(200)
            self.send_header("ETag", str(hash(body)))
            self.send_header("Content-Length", str(len(body) + Handler.extra_length))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    s = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(folder)))
    Thread(target=s.serve_forever, daemon=True).start()
    yield folder, f"http://127.0.0.1:{s.server_port}/same_name.csv", Handler
    s.shutdown()


def test_unchanged_file_is_not_saved_again(server, tmp_path):
    folder, url, _ = server
    (folder / "same_name.csv").write_text("a\n1\n")
    first = fetch(D, None, tmp_path, url)
    assert (tmp_path / first["path"]).read_text() == "a\n1\n"
    assert fetch(D, first, tmp_path, url) is None


def test_new_content_under_the_same_name_is_a_new_version(server, tmp_path):
    folder, url, _ = server
    (folder / "same_name.csv").write_text("a\n1\n")
    first = fetch(D, None, tmp_path, url)
    (folder / "same_name.csv").write_text("a\n2\n")
    second = fetch(D, first, tmp_path, url)
    assert second["sha256"] != first["sha256"]
    assert (tmp_path / first["path"]).read_text() == "a\n1\n"
    assert (tmp_path / second["path"]).read_text() == "a\n2\n"


def test_interrupted_download_is_rejected(server, tmp_path):
    folder, url, handler = server
    (folder / "same_name.csv").write_text("a\n1\n")
    handler.extra_length = 100
    with pytest.raises(Exception):
        fetch(D, None, tmp_path, url)
    assert not list((tmp_path / "raw").rglob("same_name.csv"))

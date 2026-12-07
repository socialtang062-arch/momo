"""Test that the COS fallback works: a file that is only in COS is found.

The picture files live in Tencent Cloud COS, and the local disk holds
only a cache.  So every place that reads a file *by path* has to fetch
it from COS when it is not on the disk — otherwise the exported PDF has
empty frames, the videos cannot be downloaded, and the first frame of
the next video is missing.

These tests use a fake COS client, so no network and no real bucket are
needed.
"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from platform import config, storage_service


# --------------------------------------------------------------------------
# A fake COS client: the "bucket" is a dict
# --------------------------------------------------------------------------

class _FakeClient:
    """A tiny stand-in for the COS client."""

    def __init__(self):
        self.objects = {}      # key -> bytes
        self.stamps = {}       # key -> number

    def put_object(self, Bucket=None, Key=None, Body=None, ContentType=None):
        # The real SDK wants the *content* of the file.  If it gets a
        # path instead, it happily sends the text of that path — and
        # the file in the bucket is broken without any error.  So the
        # fake is strict about it.
        if isinstance(Body, str):
            raise TypeError(
                "Body must be the file content, not the path "
                f"(got {Body!r})")
        if isinstance(Body, bytes):
            self.objects[Key] = Body
        elif hasattr(Body, "read"):
            # A file that is open for reading.
            self.objects[Key] = Body.read()
        else:
            with open(Body, "rb") as fh:
                self.objects[Key] = fh.read()
        self.stamps[Key] = 1700000000.0

    def get_object(self, Bucket=None, Key=None, LocalPath=None):
        with open(LocalPath, "wb") as fh:
            fh.write(self.objects[Key])

    def list_objects(self, Bucket=None, Prefix=""):
        contents = []
        for key in sorted(self.objects):
            if key.startswith(Prefix):
                name = key[len(Prefix):]
                if "/" not in name:
                    contents.append({"Key": key})
        return {"Contents": contents}

    def head_object(self, Bucket=None, Key=None):
        # The real SDK gives a dict back.
        if Key not in self.objects:
            raise KeyError(Key)
        return {"Last-Modified": self.stamps.get(Key, 0)}

    def delete_object(self, Bucket=None, Key=None):
        self.objects.pop(Key, None)


_fake = _FakeClient()


class _TempWorkspace:
    """A throw-away work directory, with the config pointing at it.

    The storage service works out the *kind* of a file ("generated",
    "videos", ...) from the folder it is in, and those folders come
    from `config`.  So the tests have to move the config folders too —
    otherwise every path looks like it belongs to "misc".
    """

    _DIRS = ("WORK_DIR", "DATA_DIR", "UPLOAD_DIR", "PAGES_DIR",
             "GENERATED_DIR", "MONTAGE_DIR", "SCRIPT_REFS_DIR",
             "VIDEOS_DIR", "VIDEO_REFS_DIR", "VIDEO_FRAMES_DIR")

    def __enter__(self):
        self.root = tempfile.mkdtemp(prefix="huiben-test-")
        self.saved = {name: getattr(config, name) for name in self._DIRS}
        for name in self._DIRS:
            if name == "WORK_DIR":
                value = self.root
            elif name == "DATA_DIR":
                value = os.path.join(self.root, "data")
            else:
                value = os.path.join(self.root, name.lower())
            os.makedirs(value, exist_ok=True)
            setattr(config, name, value)
        # The per-book folders are built from the base folders, so they
        # have to be built again from the new base.
        return self.root

    def __exit__(self, *exc):
        for name, value in self.saved.items():
            setattr(config, name, value)
        shutil.rmtree(self.root, ignore_errors=True)
        return False


def _install_fake():
    """Make the storage service talk to the fake client."""
    storage_service._cos_client = _fake
    storage_service._uploaded = set()
    config.ENV["COS_SECRET_ID"] = "fake"
    config.ENV["COS_SECRET_KEY"] = "fake"
    config.ENV["COS_BUCKET"] = "fake-bucket-1250000000"
    config.ENV["COS_REGION"] = "ap-hongkong"


def _restore():
    storage_service._cos_client = None
    for key in ("COS_SECRET_ID", "COS_SECRET_KEY", "COS_BUCKET", "COS_REGION"):
        config.ENV.pop(key, None)


# --------------------------------------------------------------------------
# The tests
# --------------------------------------------------------------------------

def test_upload_sends_the_file_and_not_its_path():
    """The file that lands in COS is the real file.

    The COS SDK wants the *content* of the file.  When it gets the
    path instead, it sends the text of that path — and the file in the
    bucket is broken without any error being raised.
    """
    _install_fake()
    try:
        with _TempWorkspace():
            folder = config.project_generated_dir("p_test")
            path = os.path.join(folder, "shot1.png")
            content = b"\x89PNG\r\n\x1a\n" + b"x" * 5000
            with open(path, "wb") as fh:
                fh.write(content)

            assert storage_service.upload(path, "p_test"), \
                "the file was not uploaded"

            key = storage_service.cos_key(path, "p_test")
            assert key in _fake.objects, \
                f"the file is not in the bucket (key: {key})"
            assert _fake.objects[key] == content, \
                (f"the file in COS is not the file on the disk "
                 f"({len(_fake.objects[key])} bytes instead of "
                 f"{len(content)})")
            print("  ok  upload sends the file and not its path")
    finally:
        _restore()


def test_local_path_fetches_from_cos():
    """A file that is only in COS is fetched and its path is returned."""
    _install_fake()
    try:
        with _TempWorkspace() as root:
            folder = config.project_generated_dir("p_test")
            path = os.path.join(folder, "shot1.png")
            with open(path, "wb") as fh:
                fh.write(b"PNGDATA")

            key = "generated/p_test/shot1.png"
            _fake.objects[key] = b"PNGDATA"
            _fake.stamps[key] = 1700000000.0

            # Now the local copy is gone — only COS has it.
            os.remove(path)
            assert not os.path.isfile(path)

            found = storage_service.local_path(path, "p_test")
            assert found, "the file in COS was not found"
            assert os.path.isfile(found), "the file was not written to the disk"
            with open(found, "rb") as fh:
                assert fh.read() == b"PNGDATA"
            print("  ok  local_path fetches a file that is only in COS")
    finally:
        _restore()


def test_local_path_gives_up_when_it_is_nowhere():
    """A file that is nowhere gives None — not a wrong path."""
    _install_fake()
    try:
        with _TempWorkspace():
            path = os.path.join(config.project_generated_dir("p_test"), "gone.png")
            found = storage_service.local_path(path, "p_test")
            assert found is None, "a missing file must not get a path"
            print("  ok  local_path gives None for a file that is nowhere")
    finally:
        _restore()


def test_list_folder_sees_cos_and_disk():
    """A folder is listed from the disk and from COS together."""
    _install_fake()
    try:
        with _TempWorkspace():
            folder = config.project_dir("p_test", "videos")
            os.makedirs(folder, exist_ok=True)

            # One file on the disk.
            with open(os.path.join(folder, "on_disk.mp4"), "wb") as fh:
                fh.write(b"DISK")
            # One file only in COS.
            _fake.objects["videos/p_test/in_cos.mp4"] = b"COS"
            _fake.stamps["videos/p_test/in_cos.mp4"] = 1700000000.0

            names = storage_service.list_folder(
                folder, "p_test", suffixes=(".mp4",))
            assert "on_disk.mp4" in names, "the file on the disk is missing"
            assert "in_cos.mp4" in names, "the file in COS is missing"
            print("  ok  list_folder sees the disk and COS together")
    finally:
        _restore()


def test_cos_modified():
    """The time of a file in COS is a number like os.path.getmtime()."""
    _install_fake()
    try:
        with _TempWorkspace():
            name = "a.mp4"
            path = os.path.join(config.project_dir("p_test", "videos"), name)
            key = "videos/p_test/a.mp4"
            _fake.objects[key] = b"X"
            _fake.stamps[key] = 1700000000.0
            stamp = storage_service.cos_modified(path, "p_test")
            assert stamp == 1700000000.0, f"wrong time: {stamp}"
            print("  ok  cos_modified returns the time of a file in COS")
    finally:
        _restore()


def test_pdf_export_finds_the_picture():
    """The PDF export finds a picture that is only in COS."""
    _install_fake()
    try:
        from platform import pdf_export_service

        with _TempWorkspace():
            name = "shot1.png"
            path = os.path.join(config.project_generated_dir("p_test"), name)
            with open(path, "wb") as fh:
                fh.write(b"PNGDATA")
            _fake.objects[f"generated/p_test/{name}"] = b"PNGDATA"
            os.remove(path)

            found = pdf_export_service._find_image("p_test", name)
            assert found, "the PDF export did not find the picture"
            assert os.path.isfile(found)
            print("  ok  the PDF export finds a picture that is only in COS")
    finally:
        _restore()


def test_montage_finds_the_picture():
    """The montage (nine-grid) finds a picture that is only in COS."""
    _install_fake()
    try:
        from platform import montage_service

        with _TempWorkspace():
            name = "shot1.png"
            path = os.path.join(config.project_generated_dir("p_test"), name)
            with open(path, "wb") as fh:
                fh.write(b"PNGDATA")
            _fake.objects[f"generated/p_test/{name}"] = b"PNGDATA"
            os.remove(path)

            found = montage_service._resolve(name, "p_test")
            assert found, "the montage did not find the picture"
            print("  ok  the montage finds a picture that is only in COS")
    finally:
        _restore()


def test_video_finds_the_picture():
    """The video service finds a picture that is only in COS.

    This is the first frame of the next video: when the picture cannot
    be found, the first frame is quietly missing.
    """
    _install_fake()
    try:
        from platform import video_service

        with _TempWorkspace():
            name = "shot1.png"
            path = os.path.join(config.project_generated_dir("p_test"), name)
            with open(path, "wb") as fh:
                fh.write(b"PNGDATA")
            _fake.objects[f"generated/p_test/{name}"] = b"PNGDATA"
            os.remove(path)

            found = video_service._find_local_image(name, "p_test")
            assert found, "the video service did not find the picture"
            print("  ok  the video service finds a picture that is only in COS")
    finally:
        _restore()


def test_video_finds_the_previous_video():
    """The video service finds the previous video in COS.

    The last frame of it becomes the first frame of the next video.
    """
    _install_fake()
    try:
        from platform import video_service

        with _TempWorkspace():
            name = "prev.mp4"
            folder = config.project_dir("p_test", "videos")
            path = os.path.join(folder, name)
            with open(path, "wb") as fh:
                fh.write(b"VIDEO")
            _fake.objects[f"videos/p_test/{name}"] = b"VIDEO"
            os.remove(path)

            found = video_service._find_local_video(name, "p_test", kind="prev")
            assert found, "the previous video in COS was not found"
            print("  ok  the video service finds the previous video in COS")
    finally:
        _restore()


def main():
    print("COS 回退测试")
    tests = [
        test_upload_sends_the_file_and_not_its_path,
        test_local_path_fetches_from_cos,
        test_local_path_gives_up_when_it_is_nowhere,
        test_list_folder_sees_cos_and_disk,
        test_cos_modified,
        test_pdf_export_finds_the_picture,
        test_montage_finds_the_picture,
        test_video_finds_the_picture,
        test_video_finds_the_previous_video,
    ]
    failed = 0
    for test in tests:
        try:
            test()
        except AssertionError as exc:
            print(f"  FAIL {test.__name__}: {exc}")
            failed += 1
        except Exception as exc:  # noqa: BLE001
            print(f"  ERR  {test.__name__}: {type(exc).__name__}: {exc}")
            failed += 1
    if failed:
        print(f"\n{failed} 个测试没过")
        return 1
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())

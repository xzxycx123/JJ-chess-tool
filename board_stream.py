from collections import deque
from dataclasses import dataclass
from threading import Event, Thread
from time import monotonic

from PIL import Image

from board import Recognition


SAMPLE_INTERVAL = 0.125


@dataclass(frozen=True)
class BoardFrame:
    captured_at: float
    image: Image.Image
    reading: Recognition
    revision: int


class BoardStream:
    def __init__(self, capture, recognize, geometry):
        self._frames: deque[BoardFrame | Exception] = deque(maxlen=3)
        self._stop = Event()
        Thread(target=self._sample, args=(capture, recognize, geometry), daemon=True).start()

    def _sample(self, capture, recognize, geometry):
        previous = None
        revision = 0
        while not self._stop.is_set():
            started_at = monotonic()
            try:
                image = capture()
                captured_at = monotonic()
                pixels = (image.mode, image.size, image.tobytes())
                if pixels != previous:
                    reading = recognize(image, geometry)
                    previous = pixels
                    revision += 1
                sample = BoardFrame(captured_at, image, reading, revision)
            except Exception as error:
                sample = error
            self._frames.append(sample)
            self._stop.wait(max(0, started_at + SAMPLE_INTERVAL - monotonic()))

    def take(self):
        try:
            return self._frames.popleft()
        except IndexError:
            return None

    def close(self):
        self._stop.set()

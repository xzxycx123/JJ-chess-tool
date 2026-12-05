from pathlib import Path

from PIL import Image, ImageChops, ImageEnhance, ImageStat

from board import Point


SEARCH_WIDTH = 214
REFERENCE_WIDTH = 427
MAX_MATCH_ERROR = 18


class RematchButton:
    def __init__(self, reference: Path):
        with Image.open(reference) as source:
            template = source.convert("RGB")
        self.templates = []
        for scale in (0.90, 1.0, 1.10):
            ratio = SEARCH_WIDTH / REFERENCE_WIDTH * scale
            size = round(template.width * ratio), round(template.height * ratio)
            scaled = template.resize(size, Image.Resampling.LANCZOS)
            self.templates.append((scaled, sum(ImageStat.Stat(scaled).mean)))

    def find(self, frame: Image.Image) -> Point | None:
        height = round(frame.height * SEARCH_WIDTH / frame.width)
        if height <= SEARCH_WIDTH:
            return None
        image = frame.resize((SEARCH_WIDTH, height), Image.Resampling.LANCZOS).convert("RGB")
        pixels = image.load()
        best = None
        best_error = MAX_MATCH_ERROR
        for y in range(round(height * 0.81), round(height * 0.94), 2):
            for x in range(SEARCH_WIDTH // 2 - 6, SEARCH_WIDTH // 2 + 7, 3):
                if not (_green(pixels[x - 37, y]) and _green(pixels[x + 37, y])):
                    continue
                for template, brightness in self.templates:
                    left, top = x - template.width // 2, y - template.height // 2
                    candidate = image.crop((left, top, left + template.width, top + template.height))
                    exposure = brightness / sum(ImageStat.Stat(candidate).mean)
                    if not 0.8 <= exposure <= 1.25:
                        continue
                    candidate = ImageEnhance.Brightness(candidate).enhance(exposure)
                    error = sum(ImageStat.Stat(ImageChops.difference(candidate, template)).mean) / 3
                    if error < best_error:
                        best, best_error = (x, y), error
        if best is None:
            return None
        return best[0] * frame.width / SEARCH_WIDTH, best[1] * frame.height / height


def _green(pixel: tuple[int, int, int]) -> bool:
    red, green, blue = pixel
    return green >= 100 and green >= red and green - blue >= 30

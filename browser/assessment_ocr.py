"""Local OCR of marked, visible question text. Never persist screenshots."""
from io import BytesIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from PIL import Image, ImageOps
from playwright.sync_api import Error as BrowserError
from gui.live_ocr import recognize


def _clean(value):
    # Windows Chinese OCR separates characters with spaces, including punctuation.
    return re.sub(r'(?<=[\u3400-\u9fff，。！？、；：“”（）]) +| +(?=[\u3400-\u9fff，。！？、；：“”（）])',
                  '', value.strip())


# Read only the runs of printed text between inline blanks. Their positions,
# including multiple blanks on a single line, come from the page, not OCR.
_RUNS = r"""el => {
  if (!el.querySelector('input,textarea')) return null;
  const parts = [[]], origin = el.getBoundingClientRect(), doc = el.ownerDocument;
  const walker = doc.createTreeWalker(el, 5);
  for (let node; node = walker.nextNode();) {
    if (node.nodeType === 1) {
      if (node.matches('input:not([type=hidden]):not([type=radio]):not([type=checkbox]),textarea') &&
          node.getClientRects().length) parts.push([]);
    } else if (node.data.trim() && !node.parentElement.closest('textarea, script, style, [aria-hidden=true]')) {
      const r = doc.createRange();
      r.selectNodeContents(node);
      for (const b of r.getClientRects()) if (b.width && b.height)
        parts.at(-1).push([b.x-origin.x,b.y-origin.y,b.width,b.height]);
    }
  }
  return parts;
}"""


def _crop(image, boxes, box):
    if boxes is None:
        return image
    sx, sy = image.width / box['width'], image.height / box['height']
    # Nothing outside the printed ranges (notably existing answers) reaches OCR.
    canvas = Image.new('RGB', image.size, 'white')
    for x, y, width, height in boxes:
        area = (int(x*sx), int(y*sy), round((x+width)*sx), round((y+height)*sy))
        canvas.paste(image.crop(area), area)
    return canvas.crop((max(0, int(min(x for x, *_ in boxes) * sx)),
                        max(0, int(min(y for _, y, *_ in boxes) * sy)),
                        min(image.width, round(max(x+w for x, _, w, _ in boxes) * sx)),
                        min(image.height, round(max(y+h for _, y, _, h in boxes) * sy))))


def _recognize_paths(paths, cancelled):
    if not paths or cancelled():
        return []
    values = recognize(paths)
    # Short labels sometimes produce no lines at the first scale.
    retry = []
    for index, value in enumerate(values):
        if value or cancelled():
            continue
        with Image.open(paths[index]) as image:
            if max(image.size) > 2400:
                continue
            larger = image.resize(tuple(round(d * 1.5) for d in image.size), Image.Resampling.LANCZOS)
        larger.save(paths[index])
        retry.append(index)
    if retry and not cancelled():
        for index, text in zip(retry, recognize([paths[i] for i in retry])):
            values[index] = text
    return [_clean(v) if 0 < len(v) < 2000 else '' for v in values]


def read_messages(images, cancelled):
    """Only the visible, marked assignment text is passed to local Windows OCR."""
    with TemporaryDirectory(prefix='rain-dialogue-') as folder:
        paths = []
        for data in images:
            if cancelled():
                raise ValueError('已停止识别。')
            with Image.open(BytesIO(data)) as image:
                scale = min(2, 3800 / max(image.size))
                size = tuple(max(1, round(d * scale)) for d in image.size)
                region = image.convert('RGB').resize(size, Image.Resampling.LANCZOS)
                path = Path(folder) / f'{len(paths)}.png'
                ImageOps.expand(region, border=24, fill='white').save(path)
                paths.append(path)
        results = _recognize_paths(paths, cancelled)
        if len(results) != len(paths) or not all(results):
            raise ValueError('本机未能识别开放作业的专用字体，请检查中文 OCR 或手动核对。')
        return results


def read_regions(page, registry, regions, cancelled):
    paths, sequences = [], {}
    with TemporaryDirectory(prefix='rain-question-') as folder:
        for key in dict.fromkeys(item['id'] for item in regions):
            if cancelled():
                raise ValueError('已停止识别题目。')
            if len(paths) >= 100:
                break
            handle = page.evaluate_handle('([name,id]) => window[name]?.regions?.get(id)', [registry, key])
            try:
                element = handle.as_element()
                if element is None or not element.is_visible():
                    continue
                box = element.bounding_box()
                if not box or max(box['width'], box['height']) > 2000 or box['width'] * box['height'] > 1500000:
                    continue
                runs = element.evaluate(_RUNS) or [None]
                if len(runs) > 21:
                    continue
                with Image.open(BytesIO(element.screenshot(timeout=2500, scale='css'))) as image:
                    scale = min(2, 3800 / max(image.size))
                    sequence = []
                    for i, boxes in enumerate(runs):
                        if i:
                            sequence.append(f'【空{i}】')
                        if boxes == []:
                            continue
                        path = Path(folder) / f'{len(paths)}.png'
                        region = _crop(image, boxes, box).convert('RGB')
                        size = tuple(max(1, round(d * scale)) for d in region.size)
                        region = region.resize(size, Image.Resampling.LANCZOS)
                        # Tight, single-line option labels need a margin for Windows OCR.
                        ImageOps.expand(region, border=24, fill='white').save(path)
                        sequence.append(len(paths))
                        paths.append(path)
                    sequences[key] = sequence
            except (BrowserError, OSError, ValueError):
                continue
            finally:
                handle.dispose()
        values = _recognize_paths(paths, cancelled)
        results = {}
        for key, sequence in sequences.items():
            indexes = [i for i in sequence if isinstance(i, int)]
            if indexes and all(i < len(values) and values[i] for i in indexes):
                results[key] = ''.join(values[i] if isinstance(i, int) else i for i in sequence)
        return results

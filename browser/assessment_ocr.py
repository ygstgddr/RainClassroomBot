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


# Keep printed code, punctuation and line breaks exactly as rendered. Only
# rasterize Chinese runs containing custom-font text, never a filled control.
_MIXED = r"""el => {
  if (!el.closest('.container-problem') || el.querySelector('table, a[href], img, textarea, iframe, [contenteditable]')) return null;
  const parts=[], origin=el.getBoundingClientRect(), doc=el.ownerDocument;
  let slot=0, run=null;
  function literal(s) {
    if (!s) return;
    run=null;
    if (typeof parts.at(-1)==='string') parts[parts.length-1]+=s;
    else parts.push(s);
  }
  function walk(n) {
    if (n.nodeType===3) {
      const marked=n.parentElement.closest('[class*="encrypted-font"]');
      const raw=n.data.replace(/\u00a0/g,' ');
      if (!raw.trim() && /[\r\n]/.test(raw) && !n.parentElement.closest('pre')) return;
      for (const m of raw.matchAll(/[\u3400-\u9fff\ue000-\uf8ff\ufffd]+|[^\u3400-\u9fff\ue000-\uf8ff\ufffd]+/gu)) {
        if (!/^[\u3400-\u9fff\ue000-\uf8ff\ufffd]/u.test(m[0])) {literal(m[0]);continue;}
        const r=doc.createRange();
        r.setStart(n,m.index); r.setEnd(n,m.index+m[0].length);
        if (!run) {run={raw:'',marked:false,boxes:[]};parts.push(run);}
        run.raw+=m[0];run.marked ||= !!marked;
        for (const b of r.getClientRects()) if(b.width&&b.height)
          run.boxes.push([b.x-origin.x,b.y-origin.y,b.width,b.height]);
      }
      return;
    }
    if(n.nodeType!==1 || n.matches('script,style,svg,[aria-hidden=true],.problem-remark') ||
       !n.getClientRects().length || n.ownerDocument.defaultView.getComputedStyle(n).visibility==='hidden') return;
    if (n.matches('br')) {literal('\n');return;}
    if (n.matches('input,.blank-item-dynamic')) {
      if (!n.matches('[type=hidden],[type=radio],[type=checkbox]')) literal('【空'+(++slot)+'】');
      return;
    }
    const block=n!==el && n.matches('pre,p,div');
    if (block && parts.length) literal('\n');
    for(const child of n.childNodes) walk(child);
    if (block) literal('\n');
  }
  walk(el);
  if (!parts.some(x=>x.marked)) return null;
  return parts.map(x=>typeof x==='string'?x:x.marked?{boxes:x.boxes,count:x.raw.length}:x.raw);
}"""

# Read only the runs of printed text between inline blanks. Their positions,
# including multiple blanks on a single line, come from the page, not OCR.
_RUNS = r"""el => {
  if (!el.querySelector('input,textarea,.blank-item-dynamic')) return null;
  const parts = [[]], origin = el.getBoundingClientRect(), doc = el.ownerDocument;
  const walker = doc.createTreeWalker(el, 5);
  for (let node; node = walker.nextNode();) {
    if (node.nodeType === 1) {
      if (node.matches('input:not([type=hidden]):not([type=radio]):not([type=checkbox]),textarea,span.blank-item-dynamic') &&
          node.getClientRects().length) parts.push([]);
    } else if (node.data.trim() && !node.parentElement.closest('textarea, script, style, .blank-item-dynamic, [aria-hidden=true]')) {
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


def _line(image, boxes, box):
    # Range rectangles follow the text order. OCR can reverse wrapped fragments
    # at opposite ends of two lines if sent a mostly empty rectangular crop.
    if not boxes:
        raise ValueError('文字暂未显示')
    lines = []
    for rect in boxes:
        if not lines or abs(rect[1] - lines[-1][0][1]) > rect[3] / 2:
            lines.append([])
        lines[-1].append(rect)
    tiles = [_crop(image, line, box) for line in lines]
    if len(tiles) == 1 or sum(t.width for t in tiles) > 1800:
        return _crop(image, boxes, box)
    result = Image.new('RGB', (sum(t.width for t in tiles), max(t.height for t in tiles)), 'white')
    x = 0
    for tile in tiles:
        result.paste(tile, (x, (result.height - tile.height) // 2))
        x += tile.width
    return result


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


# The exercise footer overlaps the bottom of the scrollport. Playwright's
# element screenshot considers text under this fixed bar to be fully visible.
_EXERCISE_SLICE = """(el, offset) => {
    const root = el.closest('.container-problem');
    const wrap = el.closest('.el-scrollbar__wrap');
    const footer = root?.querySelector('.student-problem-footer');
    if (!root || !wrap || !footer) return null;
    // With the Agent panel open the nested exercise can extend beyond both
    // the iframe and the outer WebView. Reveal it before measuring the tile.
    if (!offset) el.scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'});
    const view = el.ownerDocument.defaultView;
    const frame = wrap.getBoundingClientRect();
    const top = Math.max(frame.top, 0);
    const bottom = Math.min(frame.bottom, view.innerHeight, footer.getBoundingClientRect().top);
    const height = bottom - top;
    if (height < 16) return false;
    let rect = el.getBoundingClientRect();
    if (rect.top + offset < top || rect.bottom > bottom) {
        const target = rect.height <= height ? (height - rect.height) / 2 : 0;
        wrap.scrollTop += Math.round(rect.top + offset - top - target);
        rect = el.getBoundingClientRect();
    }
    if (rect.top + offset < top - 1 || rect.right > view.innerWidth + 1 || rect.left < -1)
        return false;
    return Math.floor(Math.min(bottom + 0.5 - rect.top, rect.height + 0.5));
}"""


def _render_region(page, element, box, cancelled):
    """Capture only the printed region, stitching tall exercise stems in order."""
    width, height = round(box['width']), round(box['height'])
    if width <= 0 or height <= 0:
        raise ValueError('文字暂未显示')
    offset = 0
    while offset < height:
        if cancelled():
            raise ValueError('已停止识别题目。')
        end = element.evaluate(_EXERCISE_SLICE, offset)
        if end is None and offset == 0:
            return Image.open(BytesIO(element.screenshot(timeout=2500, scale='css')))
        if not end or end <= offset:
            raise ValueError('题目文字被遮挡')
        if offset == 0:
            image = Image.new('RGB', (width, height), 'white')
        pos = element.bounding_box()
        if not pos or round(pos['width']) != width or round(pos['height']) != height:
            raise ValueError('题目布局已变化')
        clip = dict(x=round(pos['x']), y=round(pos['y']) + offset, width=width, height=end-offset)
        with Image.open(BytesIO(page.screenshot(clip=clip, scale='css', timeout=2500))) as tile:
            if tile.size != (width, end-offset):
                raise ValueError('题目区域未完整显示')
            image.paste(tile, (0, offset))
        offset = end
    return image


def read_regions(page, registry, regions, cancelled, *, _whole=False):
    paths, sequences, repeated = [], {}, {}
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
                mixed = None if _whole else element.evaluate(_MIXED)
                runs = mixed or element.evaluate(_RUNS) or [None]
                if len(runs) > (200 if mixed else 21):
                    continue
                with _render_region(page, element, box, cancelled) as image:
                    scale = min(2, 3800 / max(image.size))
                    sequence = []
                    for i, boxes in enumerate(runs):
                        if isinstance(boxes, str):
                            sequence.append(boxes)
                            continue
                        if i and not mixed:
                            sequence.append(f'【空{i}】')
                        if boxes == []:
                            continue
                        path = Path(folder) / f'{len(paths)}.png'
                        region = (_line(image, boxes['boxes'], box) if mixed else _crop(image, boxes, box)).convert('RGB')
                        size = tuple(max(1, round(d * scale)) for d in region.size)
                        region = region.resize(size, Image.Resampling.LANCZOS)
                        if mixed and region.width <= 75 and region.height <= 64:
                            # Windows OCR often ignores one or two isolated characters.
                            # Repeat the same pixels and require agreement before using them.
                            repeated[len(paths)] = boxes['count']
                            tile = Image.new('RGB', (3 * region.width + 6, region.height), 'white')
                            for offset in range(3):
                                tile.paste(region, ((region.width + 3) * offset, 0))
                            region = tile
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
        for index, count in repeated.items():
            if index < len(values):
                text = re.sub(r'[^\u3400-\u9fff]', '', values[index])
                unit = text[:count]
                values[index] = unit if len(unit) == count and unit * 3 == text else ''
        results = {}
        for key, sequence in sequences.items():
            indexes = [i for i in sequence if isinstance(i, int)]
            if indexes and all(i < len(values) and values[i] for i in indexes):
                results[key] = ''.join(values[i] if isinstance(i, int) else i for i in sequence).strip()
        if not _whole and not cancelled():
            # Some very short words only become legible with the surrounding line.
            retry = [r for r in regions if r['id'] in sequences and r['id'] not in results]
            if retry:
                results.update(read_regions(page, registry, retry, cancelled, _whole=True))
        return results

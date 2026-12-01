"""图文路由与正文容器，覆盖雨课堂 PC、专业版和 AI 学习空间。"""
import re
from urllib.parse import urlsplit


ARTICLE_BODY_SELECTORS = (
    '.lms-graph-article .content-wrap .custom-ueditor',
    '.lms-graph-article .content-wrap .online-doc',
    '.ai-graph-wrap .online-doc',
    '.graph-container #content-wrapper',
    '.graph-wrap .content .custom-ueditor',
)
ARTICLE_ATTACHMENT = '.lms-graph-article .attachment-wrap .preview-content iframe'
ARTICLE_FINISH_LABELS = ('我已阅读', '完成阅读', '已阅读')
ARTICLE_SCOPE = ('xpath=ancestor-or-self::*[self::article or '
                 'contains(concat(" ", normalize-space(@class), " "), " lms-graph-article ") or '
                 'contains(concat(" ", normalize-space(@class), " "), " graph-container ") or '
                 'contains(concat(" ", normalize-space(@class), " "), " graph-wrap ") or '
                 'contains(concat(" ", normalize-space(@class), " "), " ai-graph-wrap ")][1]')


def article_route(url, config, task):
    """Validate both identifiers, so clicking a neighboring leaf cannot start its reader."""
    classroom, leaf = (str(task.get(field, '')) for field in ('classroom_id', 'leaf_id'))
    if not all(re.fullmatch(r'[0-9]+', value) for value in (classroom, leaf)):
        return False
    page, site = urlsplit(url), urlsplit(config['base_url'])
    if (page.scheme, page.netloc) != (site.scheme, site.netloc):
        return False
    path = page.path.rstrip('/')
    template = config.get('article_path_template')
    if template and path == urlsplit(template.format(**task)).path.rstrip('/'):
        return True
    return bool(re.fullmatch(rf'(?:/v2/web/lms|/ai-workspace/lms-graph|/pro/lms/[^/]+)/{classroom}/graph/{leaf}', path))


def office_preview(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc == 'view.officeapps.live.com'

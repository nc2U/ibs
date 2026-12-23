import html
from html.parser import HTMLParser
from urllib.parse import urlparse

import markdown2
from django import template
from django.utils.safestring import mark_safe

register = template.Library()

_ALLOWED_LINK_SCHEMES = frozenset({'http', 'https', 'mailto'})


class _SafeMarkdownHtmlSanitizer(HTMLParser):
    """이메일/PDF 렌더링용 Markdown HTML 화이트리스트 Sanitizer (XSS·LFI·트래킹 픽셀 방어)"""

    ALLOWED_TAGS = frozenset({
        'p', 'br', 'strong', 'b', 'em', 'i', 'u', 's', 'del',
        'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tfoot',
        'tr', 'th', 'td', 'blockquote', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
        'hr', 'span', 'code', 'pre', 'a',
    })
    VOID_TAGS = frozenset({'br', 'hr'})
    DROP_CONTENT_TAGS = frozenset({
        'script', 'style', 'iframe', 'object', 'embed', 'svg', 'math',
        'form', 'textarea', 'template',
    })

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self._chunks: list[str] = []
        self._drop_depth = 0

    @staticmethod
    def _is_safe_href(raw_url: str) -> bool:
        url = (raw_url or '').strip()
        if not url:
            return False
        parsed = urlparse(url)
        return parsed.scheme.lower() in _ALLOWED_LINK_SCHEMES

    def handle_starttag(self, tag, attrs):
        tag_l = tag.lower()
        if tag_l in self.DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or tag_l not in self.ALLOWED_TAGS:
            return
        attr_str = ''
        if tag_l == 'a':
            for k, v in attrs:
                if k.lower() == 'href' and self._is_safe_href(v or ''):
                    escaped = html.escape((v or '').strip(), quote=True)
                    attr_str = f' href="{escaped}" rel="noopener noreferrer"'
                    break
        elif tag_l in ('td', 'th'):
            safe_parts = []
            for k, v in attrs:
                kl = k.lower()
                if kl in ('colspan', 'rowspan') and v and str(v).isdigit():
                    safe_parts.append(f' {kl}="{v}"')
            attr_str = ''.join(safe_parts)
        self._chunks.append(f'<{tag_l}{attr_str}>')

    def handle_startendtag(self, tag, attrs):
        tag_l = tag.lower()
        if self._drop_depth > 0 or tag_l not in self.ALLOWED_TAGS:
            return
        if tag_l in self.VOID_TAGS:
            self._chunks.append(f'<{tag_l}>')
        else:
            self.handle_starttag(tag, attrs)
            self._chunks.append(f'</{tag_l}>')

    def handle_endtag(self, tag):
        tag_l = tag.lower()
        if tag_l in self.DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or tag_l not in self.ALLOWED_TAGS or tag_l in self.VOID_TAGS:
            return
        self._chunks.append(f'</{tag_l}>')

    def handle_data(self, data):
        if self._drop_depth == 0:
            self._chunks.append(html.escape(data, quote=False))

    def handle_entityref(self, name):
        if self._drop_depth == 0:
            self._chunks.append(f'&{name};')

    def handle_charref(self, name):
        if self._drop_depth == 0:
            self._chunks.append(f'&#{name};')

    def get_sanitized(self) -> str:
        return ''.join(self._chunks)


def sanitize_markdown_html(raw_html: str) -> str:
    parser = _SafeMarkdownHtmlSanitizer()
    parser.feed(raw_html or '')
    parser.close()
    return parser.get_sanitized()


@register.filter(name='markdown')
def markdown_filter(value):
    if not value:
        return ''
    raw_html = markdown2.markdown(str(value))
    return mark_safe(sanitize_markdown_html(raw_html))

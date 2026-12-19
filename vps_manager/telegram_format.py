"""Safe formatting of basic Markdown for Telegram HTML."""

import re
from html import escape

INLINE = re.compile(r"(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\n]+\*)")


def _inline(text: str) -> str:
    output: list[str] = []
    pos = 0

    for match in INLINE.finditer(text):
        output.append(escape(text[pos : match.start()], quote=False))
        token = match.group()

        if token.startswith("**"):
            output.append("<b>" + escape(token[2:-2], quote=False) + "</b>")
        elif token.startswith("`"):
            output.append("<code>" + escape(token[1:-1], quote=False) + "</code>")
        else:
            output.append("<i>" + escape(token[1:-1], quote=False) + "</i>")

        pos = match.end()

    output.append(escape(text[pos:], quote=False))
    return "".join(output)


def render_telegram_html(text: str) -> str:
    output: list[str] = []
    code: list[str] | None = None

    for line in text.split("\n"):
        if line.strip().startswith("```"):
            if code is None:
                code = []
            else:
                output.append("<pre>" + escape("\n".join(code), quote=False) + "</pre>")
                code = None
            continue

        if code is not None:
            code.append(line)
            continue

        heading = re.match(r"^#{1,6}\s+(.+)$", line)

        if heading:
            title = heading.group(1).replace("**", "")
            output.append("<b>" + escape(title, quote=False) + "</b>")
        else:
            line = re.sub(r"^(\s*)[-*]\s+", r"\1• ", line)
            output.append(_inline(line))

    if code:
        output.append("<pre>" + escape("\n".join(code), quote=False) + "</pre>")

    return "\n".join(output)

# Decision 2026-12-08 (owner): the architecture review checks that a PR follows the architecture rules,
# not its size. A PR the review hands to the model declares its architecture in a `## Architecture`
# section of its body; contributing-rules checks the section is present and architecture_review hands it to the
# model. This module is the one parser both use: pure standard library, no imports from the repository.
"""Parse the ``## Architecture`` section of a pull request body."""

from __future__ import annotations

import re

HEADING = '## Architecture'
KEYS = ('模块与公共面', '边界账本', '生成物', '契约影响', 'actor turn 等待')
_KEY_LINE = re.compile('(?:- )?\\s*(' + '|'.join(map(re.escape, KEYS)) + ')[:：](.*)')


def parse(body: str | None) -> tuple[str | None, list[str]]:
    """Return the section text (None without the heading) and the keys it lacks, in key order.

    The heading is a line that is exactly ``## Architecture`` apart from trailing whitespace. The
    section runs to the next line starting with ``## `` or to the end of the body. A key line starts,
    after leading whitespace and an optional ``- ``, with the key and an ASCII or full-width colon,
    followed by a non-empty value (``无`` is a value).
    """
    lines = (body or '').splitlines()
    start = next((index for index, line in enumerate(lines) if line.rstrip() == HEADING), None)
    if start is None:
        return None, list(KEYS)
    end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith('## ')), len(lines))
    section = [line.rstrip() for line in lines[start + 1:end]]
    found = {match[1] for line in section if (match := _KEY_LINE.fullmatch(line.strip())) and match[2].strip()}
    return '\n'.join(section).strip('\n'), [key for key in KEYS if key not in found]


def message(text: str | None, missing: list[str]) -> str:
    """Return the contributing-rules failure text for a missing section or missing keys."""
    part = '' if text is None else '（或其中的 ' + '、'.join(missing) + '）'
    return f'PR 正文缺少 {HEADING} 一节{part}；编辑 PR 正文补齐后本检查自动重跑。'

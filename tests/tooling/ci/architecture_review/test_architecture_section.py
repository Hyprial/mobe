"""The shared parser of the pull request body's ``## Architecture`` section."""

import pytest

from scripts.ci import architecture_section as section

KEYS = ['模块与公共面', '边界账本', '生成物', '契约影响', 'actor turn 等待']
FULL = '\n'.join(f'- {key}：无' for key in KEYS)
WHOLE = 'PR 正文缺少 ## Architecture 一节；编辑 PR 正文补齐后本检查自动重跑。'


def body(text, heading='## Architecture'):
    return f'Submitted-by: agent:claude-code\n\n## 动机\n说明\n\n{heading}\n{text}\n'


def test_the_five_keys_are_fixed():
    assert list(section.KEYS) == KEYS


@pytest.mark.parametrize('heading', ['### Architecture', '# Architecture', '## architecture', '## Architecture notes',
                                     '##Architecture', '- ## Architecture'])
def test_without_the_level_2_heading_there_is_no_section(heading):
    text, missing = section.parse(body(FULL, heading))
    assert text is None
    assert missing == KEYS


def test_an_empty_or_absent_body_has_no_section():
    assert section.parse('') == (None, KEYS)
    assert section.parse(None) == (None, KEYS)


def test_a_complete_section_has_no_missing_key():
    text, missing = section.parse(body(FULL))
    assert missing == []
    assert text == FULL


def test_trailing_whitespace_after_the_heading_and_crlf_lines_are_accepted():
    text, missing = section.parse(body(FULL, '## Architecture  ').replace('\n', '\r\n'))
    assert missing == []
    assert text == FULL


@pytest.mark.parametrize('dropped', [['边界账本'], ['生成物', 'actor turn 等待']])
def test_missing_keys_are_listed_in_key_order(dropped):
    lines = [f'- {key}：无' for key in KEYS if key not in dropped]
    assert section.parse(body('\n'.join(lines)))[1] == dropped


def test_full_width_and_ascii_colons_with_or_without_a_dash_prefix():
    lines = ['模块与公共面：scripts/ci 新增解析模块', '- 边界账本: 无', '-  生成物:无', '契约影响： 无', '  - actor turn 等待：无']
    assert section.parse(body('\n'.join(lines)))[1] == []


@pytest.mark.parametrize('line', ['- 生成物：', '- 生成物：   ', '- 生成物:', '- 生成物', '- 生成物 无'])
def test_a_key_needs_a_colon_and_a_value(line):
    lines = [f'- {key}：无' for key in KEYS if key != '生成物'] + [line]
    assert section.parse(body('\n'.join(lines)))[1] == ['生成物']


@pytest.mark.parametrize('line', ['说明 生成物：无', '生成物说明：无', '* 生成物：无', '> 生成物：无'])
def test_a_key_starts_the_line_and_is_followed_by_the_colon(line):
    lines = [f'- {key}：无' for key in KEYS if key != '生成物'] + [line]
    assert section.parse(body('\n'.join(lines)))[1] == ['生成物']


def test_the_value_无_counts_as_a_value():
    assert section.parse(body('\n'.join(f'{key}：无' for key in KEYS)))[1] == []


def test_the_section_ends_at_the_next_level_2_heading():
    first, rest = '\n'.join(f'- {key}：无' for key in KEYS[:2]), '\n'.join(f'- {key}：无' for key in KEYS[2:])
    text, missing = section.parse(body(f'{first}\n\n## 验证\n{rest}'))
    assert text == first
    assert missing == KEYS[2:]


def test_a_level_3_heading_stays_inside_the_section():
    first, rest = '\n'.join(f'- {key}：无' for key in KEYS[:2]), '\n'.join(f'- {key}：无' for key in KEYS[2:])
    text, missing = section.parse(body(f'{first}\n### 细节\n{rest}'))
    assert missing == []
    assert text == f'{first}\n### 细节\n{rest}'


def test_the_failure_message_names_the_whole_section_or_the_missing_keys():
    assert section.message(None, KEYS) == WHOLE
    assert section.message('- 模块与公共面：无', ['边界账本', '生成物']) == (
        'PR 正文缺少 ## Architecture 一节（或其中的 边界账本、生成物）；编辑 PR 正文补齐后本检查自动重跑。')
    assert section.message('- 模块与公共面：无', ['生成物']) == (
        'PR 正文缺少 ## Architecture 一节（或其中的 生成物）；编辑 PR 正文补齐后本检查自动重跑。')

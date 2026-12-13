"""The numbered changelog is the source of the Windows release version."""
from datetime import date
import re
import sys

from app_resources import resource_path


CHANGELOG = resource_path('resources/help/library/CHANGELOG.md' if getattr(sys, 'frozen', False)
                          else 'CHANGELOG.md')
ENTRY = re.compile(r'\[(\d{4}\.\d{2}\.\d{2}\.[1-9]\d{0,4})\] +(.+)')


def numbered_releases(notes):
    sections = re.split(r'^## +(.+)$', notes, flags=re.MULTILINE)[1:]
    releases = []
    previous = None
    for heading, body in zip(sections[::2], sections[1::2], strict=True):
        match = ENTRY.fullmatch(heading.strip())
        if not match:
            if not releases:
                break
            continue  # Older date-only entries remain available in the full log.
        version, title = match.groups()
        day, revision = version.rsplit('.', 1)
        order = (date.fromisoformat(day.replace('.', '-')), int(revision))
        changes = [line[2:].strip() for line in body.splitlines() if line.startswith('- ') and line[2:].strip()]
        if not changes or order[1] > 65535 or (previous is not None and order >= previous):
            raise ValueError(f'更新记录 {version} 须有变更条目，版本号须唯一并按新到旧排列。')
        releases.append((version, title, changes))
        previous = order
    if not releases:
        raise ValueError('CHANGELOG.md 首节须为 ## [YYYY.MM.DD.N] 更新主题，并填写变更条目。')
    return releases


def project_version():
    return numbered_releases(CHANGELOG.read_text(encoding='utf-8-sig'))[0][0]


if __name__ == '__main__':
    print(project_version())

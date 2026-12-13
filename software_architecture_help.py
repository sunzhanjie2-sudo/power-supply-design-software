"""Open an installed operation tutorial at the chapter selected on the diagram."""

import re

from app_resources import resource_path
from help_library import open_reader


def open_architecture_tutorial(topic, parent):
    if not re.fullmatch(r'[a-z]+', topic):
        raise ValueError('Invalid architecture tutorial topic')
    chapter = topic if topic != 'index' and resource_path(f'resources/help/operations/{topic}.html').is_file() else None
    open_reader(parent, 'operations', chapter)

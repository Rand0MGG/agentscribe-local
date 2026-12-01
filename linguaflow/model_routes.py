"""Model route identifiers shared by API clients, course permissions and saved evidence."""
from dataclasses import dataclass, field

from .knowledge.schemas import DEFAULT_TEXT_MODEL

DEFAULT_URLS = {'deepseek': 'https://api.deepseek.com', 'openai': 'https://api.openai.com/v1'}
LEGACY_ID = 'deepseek-default'


@dataclass(frozen=True)
class ModelRoute:
    connection_id: str
    name: str
    provider: str
    base_url: str
    model: str
    api_key: str = field(default='', repr=False, compare=False)
    selection_revision: str = ''


LEGACY_ROUTE = ModelRoute(LEGACY_ID, 'DeepSeek', 'deepseek', DEFAULT_URLS['deepseek'], DEFAULT_TEXT_MODEL,
                          selection_revision='legacy')

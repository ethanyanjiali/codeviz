"""Static indexer: repository -> JSON index of modules, symbols and imports.

Public API:
    analyze_repo(path, include_tests=False, include=None, languages=None) -> dict
    assign_groups(index, {group_id: [prefixes]}) -> {module: group_id}
    outline_for_llm(index, max_chars=180_000, scope=None) -> str
    modules_in_scope(index, prefixes) -> set[str]
"""

from .core import INDEXER_VERSION, analyze_repo
from .views import areas_text, code_areas, level_coverage, assign_groups, code_highlights, modules_in_scope, outline_for_llm

__all__ = ["INDEXER_VERSION", "analyze_repo", "areas_text", "assign_groups", "code_areas", "level_coverage", "code_highlights", "modules_in_scope", "outline_for_llm"]

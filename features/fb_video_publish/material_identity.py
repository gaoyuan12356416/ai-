"""Keep Page IDs numeric while allowing exact episode resources in Excel."""
import re


def is_episode_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{32}", value) is not None


def material_id_text(value):
    if is_episode_id(value):
        return value.lower()
    if not isinstance(value, bool) and re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        return str(value)
    raise ValueError("resource_id必须为数字素材ID或32位剧集ID，请使用文本格式")

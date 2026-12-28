"""Classify anonymous read candidates using the original comparison heuristic."""

import re


def classify(s):
    if re.search(
        r"\b(delete|insert|update|create|drop|alter|replace|upsert|grant|revoke|rm|mv|kill|unlink|cp|mkdir|touch|systemctl|service|write|write_text|write_bytes|post|push|deploy|restart|patch|commit|put|set|chmod|chown|tee|truncate|flush|send|sleep|transact|attach|load_extension|vacuum|trigger|upload|remove|appendfile|cancel|npm|bun|pip|source|subprocess|popen|executescript|execfile|submit|requests|curl|wget|http|ssh|authorized_keys|secret|cookies|password|auth|token)\b|apply_patch|write_stdin|>>|>\s*[./~A-Za-z]|\.execute\w*many|os\.system",
        s,
    ):
        tag = "excluded"
    elif "all_tools" in s or "list_mcp" in s:
        tag = "inventory"
    elif re.search(r"(mode=ro|query_only|--readonly|-readonly|read.only)", s) and "select" in s:
        tag = "query_ro"
    elif "select" in s and "from" in s:
        tag = "query"
    elif re.search(
        r"\b(rg|grep|head|tail|cat|find|ls|wc|stat|du|read_text|readlines|git (status|show|log)|pwd)\b|sed -n|\.read\(",
        s,
    ):
        tag = "file"
    else:
        tag = "other"
    return tag if tag not in ("excluded", "other") else None

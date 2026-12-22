"""Local auth ID, Facebook app user and Business Manager assignee are distinct."""
from typing import NamedTuple

class Target(NamedTuple):
    info: str
    graph: str
    member: str

BM="163392938074395"
TARGETS={
    "913":Target("379","122149606988021303","122149606988021303"),
    "1":Target("1","3338038559568732","1384372466600595"),
    "9":Target("8","224702779666334","122242947560142743"),
    "73":Target("58","224702779666334","122242947560142743"),
}
# Three different assignees. Alternate the two authorizations of the same
# person on successive turns. Never submit two grants for a shared identity.
ROTATION=("913","1","9","913","1","73")

def owner(r):
    actor=r.get("operator","913")
    t=TARGETS.get(actor)
    if (t and r.get("system_user")==t.member and r.get("business")==BM and
        (actor=="913" or r.get("graph_user")==t.graph)):
        return actor

def choose(cursor,available,disabled,page):
    for offset in range(len(ROTATION)):
        index=(cursor+offset)%len(ROTATION)
        actor=ROTATION[index]
        if actor in available and (TARGETS[actor].graph,page) not in disabled:
            return actor,(index+1)%len(ROTATION)
    return None,cursor

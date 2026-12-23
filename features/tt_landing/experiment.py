"""Use the origin page assignment for both the funnel and the bill join."""


def boundaries(db):
    starts = dict(db.execute('SELECT name,start FROM tt_experiment'))
    ab = starts.get('tt-detail-v1', '')
    sticky = starts.get('tt-detail-sticky-v1', '')
    abc = starts.get('tt-detail-abc-v1', '')
    clip = starts.get('tt-clip-v1', '')
    return dict(first=ab or sticky or abc or clip, ab=ab, sticky=sticky, abc=abc, clip=clip,
                direct=starts.get('tt-direct-abc-v1', ''))


# e is the event, p the original opening. The event can be from a later
# experiment period. Neither a subsequent click nor a bill can reassign it.
ORIGIN = """
    JOIN tt_visit v ON v.file_key=e.file_key AND v.offset=e.offset
    JOIN tt_visit a ON a.visit=v.visit AND a.arm<>''
    JOIN event p ON p.file_key=a.file_key AND p.offset=a.offset
"""
IN_EXPERIMENT = """
    :first<>'' AND p.kind='page' AND p.stamp>=:first AND p.stamp<=e.stamp
    AND p.traffic<>'机器人或工具' AND e.traffic<>'机器人或工具'
    AND ((a.arm IN ('a','b') AND (:abc='' OR p.stamp<:abc))
      OR (a.arm IN ('abc_a','abc_b','abc_c') AND :abc<>'' AND p.stamp>=:abc)
      OR (a.arm IN ('clip1_a','clip1_b') AND :clip<>'' AND p.stamp>=:clip))
"""

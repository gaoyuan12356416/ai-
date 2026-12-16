"""Rebuild the Shorts channel caption font with fonttools==4.62.1.

Run python channel_font.py <local google/fonts checkout> from this folder.
Source: https://github.com/google/fonts/tree/99c71a05dd6b9e1224bd42d3ecef52ad91f72f65/ofl
Inputs are checked by SHA-256. The derived font retains the SIL OFL.
"""
import argparse
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from fontTools import subset
from fontTools.merge import Merger
from fontTools.ttLib import TTFont
from fontTools.ttLib.scaleUpem import scale_upem
from fontTools.varLib.instancer import instantiateVariableFont


DEST = Path(__file__).resolve().parents[2] / 'features/youtube_auto_publish/shorts_fonts'
SOURCES = {
    'notosans/NotoSans[wdth,wght].ttf': 'bfb7bb691513f12e734dc346c03a03f784912432d7e3fa8e56efcf906fe86b3d',
    'notosansthai/NotoSansThai[wdth,wght].ttf': '5a1c559bb539583c8a1fd99d1c5b9491e5e14478c9cd2bd0970d5c3096cc9ef8',
    'notosanssc/NotoSansSC[wght].ttf': 'a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da',
    'notosanskr/NotoSansKR[wght].ttf': '194018e6b2b293a7964f037b25c0249ce1418bc9ab3c971060a03aa57861e252',
    'notoemoji/NotoEmoji[wght].ttf': 'de6c18832938afc99caf132b39d6a30a19bac7f2e812e28db2535b4608d27551',
}


def keep(family, cp):
    # Keep Thai combining marks and the full Hangul syllable block. For Han
    # use the union of common Simplified, Traditional and Japanese sets.
    if family == 'notosansthai':
        return 0x0E00 <= cp < 0x0E80
    if family == 'notosanskr':
        return (0xAC00 <= cp < 0xD7A4 or 0x1100 <= cp < 0x1200 or 0x3130 <= cp < 0x3190)
    if family == 'notosanssc':
        if 0x4E00 <= cp < 0xA000:
            return any(chr(cp).encode(codec, 'ignore') for codec in ('gb2312', 'big5', 'shift_jis'))
        return 0x3000 <= cp < 0x3130 or 0xFF00 <= cp < 0xFFF0
    return True


def make_part(source, dest, seen):
    font = TTFont(source, recalcTimestamp=False)
    chars = {cp for cp in font.getBestCmap() if cp not in seen and keep(source.parent.name, cp)}
    seen.update(chars)
    options = subset.Options()
    options.hinting = False
    options.drop_tables += ['BASE', 'vhea', 'vmtx', 'VVAR']
    if source.parent.name in ('notosanssc', 'notosanskr', 'notoemoji'):
        options.layout_features = []
    job = subset.Subsetter(options=options)
    job.populate(unicodes=chars)
    job.subset(font)
    axes = {a.axisTag: 700 if a.axisTag == 'wght' else a.defaultValue for a in font['fvar'].axes}
    instantiateVariableFont(font, axes, inplace=True, overlap=False)
    if font['head'].unitsPerEm != 1000:
        scale_upem(font, 1000)
    del font['STAT']
    font.save(dest)


def build(repo):
    copyrights, parts, seen = [], [], set()
    terms = None
    with TemporaryDirectory() as tmp:
        for path, digest in SOURCES.items():
            src = repo / 'ofl' / path
            if hashlib.sha256(src.read_bytes()).hexdigest() != digest:
                raise ValueError(f'Unexpected source {src}')
            notice, license_text = src.with_name('OFL.txt').read_text('utf-8').split('\n\n', 1)
            if terms is not None and terms != license_text:
                raise ValueError('Expected identical SIL OFL terms')
            terms = license_text
            if notice not in copyrights:
                copyrights.append(notice)
            part = Path(tmp) / src.name
            make_part(src, part, seen)
            parts.append(str(part))
        font = Merger().merge(parts)
    font.recalcTimestamp = False
    # Preserve the first build's OpenType timestamp for reproducible archives.
    font['head'].modified = font['head'].created = 3880238569
    font['head'].macStyle = 1
    font['OS/2'].fsSelection = (font['OS/2'].fsSelection & ~64) | 32
    family = 'Channel Sans'
    names = {
        0: '\n'.join(copyrights), 1: family, 2: 'Bold', 3: 'ChannelSans-Bold-1.0',
        4: family + ' Bold', 5: 'Version 1.0', 6: 'ChannelSans-Bold',
        13: 'Licensed under the SIL Open Font License, Version 1.1.',
        14: 'https://openfontlicense.org/',
    }
    font['name'].names.clear()
    for key, value in names.items():
        font['name'].setName(value, key, 3, 1, 0x409)
    if seen - font.getBestCmap().keys():
        raise ValueError('The font merger dropped requested code points')
    DEST.mkdir(exist_ok=True)
    font.save(DEST / 'ChannelSans-Bold.ttf')
    license_body = '\n'.join(line.rstrip() for line in terms.splitlines())
    (DEST / 'OFL.txt').write_bytes((names[0] + '\n\n' + license_body + '\n').encode('utf-8'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repo', type=Path)
    build(parser.parse_args().repo)

"""Pre-bake five localized prompts and the 36 display glyphs. No font files on workers."""
import base64

from playwright.sync_api import sync_playwright
from bake import ASSETS

# The visible tap does not assume a particular YouTube display name or a TT handle.
COPY = {
    'en': ['Remember this code', 'Tap my avatar', 'Open the first link', 'Enter the code', 'Keep watching'],
    'es': ['Recuerda este código', 'Toca mi foto de perfil', 'Abre el primer enlace', 'Escribe el código', 'Sigue viendo'],
    'fr': ['Retiens ce code', 'Touche ma photo de profil', 'Ouvre le premier lien', 'Saisis le code', 'Voir la suite'],
    'de': ['Merk dir den Code', 'Tippe auf mein Profilbild', 'Öffne den ersten Link', 'Gib den Code ein', 'Weiterschauen'],
    'pt': ['Guarde este código', 'Toque na minha foto', 'Abra o primeiro link', 'Digite o código', 'Continue assistindo'],
    'it': ['Ricorda il codice', 'Tocca il mio avatar', 'Apri il primo link', 'Inserisci il codice', 'Continua a guardare'],
    'id': ['Ingat kode ini', 'Ketuk foto profil saya', 'Buka tautan pertama', 'Masukkan kode', 'Lanjut menonton'],
    'ms': ['Ingat kod ini', 'Ketik gambar profil saya', 'Buka pautan pertama', 'Masukkan kod', 'Teruskan menonton'],
    'tr': ['Bu kodu hatırla', 'Profil resmime dokun', 'İlk bağlantıyı aç', 'Kodu gir', 'İzlemeye devam et'],
    'vi': ['Ghi nhớ mã này', 'Nhấn ảnh đại diện của tôi', 'Mở liên kết đầu tiên', 'Nhập mã', 'Xem tiếp'],
    'ru': ['Запомни этот код', 'Нажми на мой аватар', 'Открой первую ссылку', 'Введи код', 'Смотреть дальше'],
    'pl': ['Zapamiętaj kod', 'Dotknij mojego awatara', 'Otwórz pierwszy link', 'Wpisz kod', 'Oglądaj dalej'],
    'ro': ['Reține acest cod', 'Apasă pe poza mea', 'Deschide primul link', 'Introdu codul', 'Urmărește în continuare'],
    'cs': ['Zapamatuj si kód', 'Klepni na můj avatar', 'Otevři první odkaz', 'Zadej kód', 'Sleduj dál'],
    'zh-cn': ['记住这个剧码', '点我的头像', '打开主页第一个链接', '输入剧码搜索', '继续追剧'],
    'zh-tw': ['記住這組劇碼', '點我的頭像', '開啟首頁第一個連結', '輸入劇碼搜尋', '繼續追劇'],
    'ko': ['이 코드를 기억하세요', '제 프로필 사진을 누르세요', '첫 번째 링크를 여세요', '코드를 입력하세요', '이어서 시청하세요'],
    'ja': ['このコードを覚えてね', '私のアイコンをタップ', '最初のリンクを開く', 'コードを入力', '続きを見る'],
    'th': ['จำรหัสนี้ไว้', 'แตะรูปโปรไฟล์ของฉัน', 'เปิดลิงก์แรก', 'ป้อนรหัส', 'ดูต่อเลย'],
    'hi': ['यह कोड याद रखें', 'मेरी प्रोफ़ाइल फ़ोटो पर टैप करें', 'पहला लिंक खोलें', 'कोड डालें', 'आगे देखें'],
    'ar': ['تذكّر هذا الرمز', 'اضغط على صورتي', 'افتح الرابط الأول', 'أدخل الرمز', 'واصل المشاهدة'],
    'fil': ['Tandaan ang code', 'I-tap ang larawan ko', 'Buksan ang unang link', 'Ilagay ang code', 'Manood pa'],
}

JS = """
({lang, lines}) => {
  const c = document.createElement('canvas'), glyphs = !lines;
  c.width = glyphs ? 96 * 6 : 600;
  c.height = glyphs ? 130 * 6 : 560;
  const g = c.getContext('2d');
  g.textAlign='center';
  if (glyphs) lines = [...'0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'];
  const face = {'zh-cn':'Microsoft YaHei','zh-tw':'Microsoft JhengHei',ko:'Malgun Gothic',
                ja:'Yu Gothic',hi:'Nirmala UI',th:'Leelawadee UI',ar:'Tahoma',vi:'Segoe UI'}[lang];
  lines.forEach((line, i)=>{
    const hero=(i===0||i===4)
    const x=glyphs ? i%6*96+48 : 300, y=glyphs ? Math.floor(i/6)*130+65 : i*112+56;
    const family = glyphs ? '700 111px "Segoe UI"' : face ? '700 '+(hero?53:48)+'px "'+face+'"' :
                   (hero && lang!=='ru' ? 'italic 61px Georgia' : '55px Georgia');
    g.font=family+', "Segoe UI", sans-serif';
    const limit = glyphs ? 91 : 564;
    if(!glyphs && g.measureText(line).width > limit) {
       const factor=limit/g.measureText(line).width;
       g.font=g.font.replace(/([0-9.]+)px/,(_,n)=>Math.floor(Number(n)*factor)+'px');
    }
    const box=g.measureText(line), baseline=y+(box.actualBoundingBoxAscent-box.actualBoundingBoxDescent)/2;
    const gold=g.createLinearGradient(0,y-38,0,y+42)
    gold.addColorStop(0,'#fff9e2');gold.addColorStop(.51,'#ffe6ad');gold.addColorStop(1,'#efbd77')
    g.fillStyle=glyphs?gold:'#fffdf9'
    g.shadowBlur=glyphs?4:7;g.shadowOffsetY=2;g.shadowColor='#000715ab'
    g.fillText(line,x,baseline,limit)
  })
  return c.toDataURL("image/png").split(",")[1];
}
"""


def bake():
    with sync_playwright() as manager:
        browser = manager.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        for lang, lines in dict(COPY, glyphs=None).items():
            data = page.evaluate(JS, dict(lang=lang, lines=lines))
            (ASSETS / (lang+".png")).write_bytes(base64.b64decode(data))
        browser.close()


if __name__ == '__main__':
    bake()

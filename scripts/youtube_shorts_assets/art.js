'use strict';
const el=document.createElement("canvas"),g=el.getContext("2d",{alpha:true});
el.width=1080;el.height=1920;
const W=720,H=1280,C=331,pi=Math.PI,TW=2*pi,ice='#c8e8ff',milk='#fffdf9',gold='#ffe1a6',pearl='#fff4da',navy='#0a1321'
let imageBank={}
const sat=x=>Math.min(1,Math.max(0,x)),ease=x=>(x=sat(x),x*x*(3-2*x)),smooth=x=>(x=sat(x),x*x*x*(10+x*(6*x-15)))
const at=(t,s,e)=>smooth((t-s)/(e-s)),span=(t,a,b,c,d)=>at(t,a,b)*(1-at(t,c,d)),mix=(l,r,p)=>l+(r-l)*p
function save(fn){g.save();fn();g.restore()}
function group(alpha,fn){if(alpha<.0002)return;save(()=>{g.globalAlpha*=sat(alpha);fn()})}
function shift(op,x,y,fn){group(op,()=>{g.translate(x,y);fn()})}
const draw=(i,x,y,w,h)=>g.drawImage(typeof i==='object'?i:imageBank[i],x,y,w,h)
function rr(x,y,w,h,r,fill,stroke,sw=1){g.beginPath();g.roundRect(x,y,w,h,Math.min(r,w/2,h/2));if(fill){g.fillStyle=fill;g.fill()}if(stroke){g.strokeStyle=stroke;g.lineWidth=sw;g.stroke()}}
function circle(x,y,r,fill,stroke,width=1){if(r<=0)return;g.beginPath();g.arc(x,y,r,0,TW);if(fill){g.fillStyle=fill;g.fill()}if(stroke){g.strokeStyle=stroke;g.lineWidth=width;g.stroke()}}
function ln(x,y,x1,y1,col,sw=1){g.beginPath();g.moveTo(x,y);g.lineTo(x1,y1);g.strokeStyle=col;g.lineWidth=sw;g.stroke()}
function shape(path,col,fill=false,sw=2){const p=new Path2D(path);if(fill){g.fillStyle=col;g.fill(p)}else{g.lineWidth=sw;g.strokeStyle=col;g.stroke(p)}}
function linear(x,y,xx,yy,...stops){const o=g.createLinearGradient(x,y,xx,yy);for(const s of stops)o.addColorStop(...s);return o}
function rect(x,y,w,h,col){g.fillStyle=col;g.fillRect(x,y,w,h)}
function light(x,y,w,h,co){if(w<.01||h<.01)return;save(()=>{g.translate(x,y);g.scale(w,h);const z=g.createRadialGradient(0,0,0,0,0,1);z.addColorStop(0,co);z.addColorStop(1,co.slice(0,7)+'00');rect(-1,-1,2,2,z)})}
function shadow(a,b,dx,dy){g.shadowColor=a;g.shadowBlur=b;g.shadowOffsetX=dx;g.shadowOffsetY=dy}
function font(size,face='UI',weight=500,gap=0){g.font=weight+' '+size+'px "'+face+'","Segoe UI",sans-serif';g.letterSpacing=gap+'px';g.textBaseline='alphabetic';g.textAlign='left'}
function txt(s,x,y,size,co=milk,face='UI',weight=500,gap=0,align='center',limit=650){
 save(()=>{font(size,face,weight,gap);const m=g.measureText(s),basis=g.measureText('H');
 const w=Math.min(m.width,limit);g.fillStyle=co;
 g.fillText(s,x-(align==='left'?0:align==='right'?w:w/2)+gap*.5,y+basis.actualBoundingBoxAscent*.50,limit)})
}
function shine(x,y,r,a=1){
 group(a,()=>{light(x,y,r*3.1,r*1.5,'#ffdb885c');light(x,y,r*5.2,r*.34,'#ffde9959')
 shift(1,x,y,()=>{g.scale(r,r);shape('M0 -1 C.09 -.13 .1 -.1 .72 0 C.1 .1 .1 .13 0 1 C-.1 .13 -.1 .1 -.72 0 C-.1 -.1 -.09 -.13 0 -1',pearl,true)})})
}
function ornament(x,y,l,v){
 if(v<.001)return
 const w=l*v
 ln(x-w,y,x+w,y,linear(x-w,y,x+w,y,[0,'#ffd58a00'],[.4,'#ffdf96b5'],[.5,'#efcb7f00'],[.6,'#ffdf96b5'],[1,'#ffd58a00']),.9)
 shine(x,y,8,v)
}
function metal(y,h=65){return linear(0,y-h*.57,0,y+h*.55,[0,'#fff8e4'],[.48,'#ffe9b9'],[1,'#f6c883'])}
function mark(x,y,size=48){save(()=>{rr(x-size*.5,y-size*.5,size,size,size*.235,'#351127');g.clip();draw('logo',x-size*.5,y-size*.5,size,size)})}
function tap(t,start,x,y,hold=0,scale=1){
 const p=t-start
 if(p<-.24||p>.62+hold)return
 const pressed=span(p,-.19,.02,.09+hold,.34+hold)
 const ring=sat((p+.025)/(hold+.56))
 group(pressed,()=>{light(x,y,63*scale,63*scale,'#ffe2a558');circle(x,y,19*scale,'#ffecbb33','#fff4dacc',1.5);circle(x,y,8.5*scale,pearl)})
 if(hold&&p>0&&p<hold+.18)group(1-at(p,hold,hold+.18),()=>{g.beginPath();g.arc(x,y,30*scale,-pi/2,-pi/2+TW*sat(p/hold));g.strokeStyle=gold;g.lineWidth=2.5;g.stroke()})
 group(Math.sin(pi*ring)**.7,()=>circle(x,y,(19+36*(1-(1-ring)**2))*scale,null,'#ffe8b9cb',1.75))
}
function focus(x,y,w,h,r,t,op=1){
 group(op,()=>{save(()=>{shadow('#f7c98459',17,0,0);rr(x,y,w,h,r,'#ffe0a413','#f9d9a7',1.7)})
 const k=(Math.sin(t*3.1)+1)*.5
 light(x+w*(.3+.4*k),y,w*.24,1.8,'#fffbe0c2')})
}
window.attach=async obj=>{for(const [key,val] of Object.entries(obj)){const im=new Image();im.src=val;await im.decode();imageBank[key]=im}}
window.loadType=async obj=>{for(const [name,v] of Object.entries(obj)){const f=new FontFace(name,'url('+v.src+')',{weight:v.w});await f.load();document.fonts.add(f)}}
function flurries(t,amp,front){
 group(amp,()=>{
  const sign=(i)=>Math.sin(i*191+86)*.5+.5
  for(let j=0;j<(front?16:87);j++){
   let n=j+(front?92:5),dist=front?.70+sign(n)*.3:sign(n)*.65+.1
   let y=((n*383.33+t*(21+52*dist))%1460+1460)%1460-100
   let x=(((n*827.523)-t*(6+dist*14)+15*Math.sin(n+t*.7))%866+866)%866-72
   let radius=front?3+7*dist:.45+dist*1.85
   const inner=x>60&&x<600&&y>340&&y<980
   const strength=(inner?.33:.88)*(.65+.24*Math.sin(n+t*1.2))
   if(front)group(strength,()=>light(x,y,radius,radius*1.09,n%4===0?'#ffdd974f':'#e9efff43'))
   else circle(x,y,radius,'rgba(227,241,255,'+strength*(.26+.32*sign(n*7))+')')
  }
 })
}
function grade(t){
 const stage=at(t,-1.55,.05)
 const dark=span(t,.35,2.18,7.26,8.64)
 group(stage,()=>{
  rect(0,0,720,1280,linear(0,0,0,1280,[0,'#04122438'],[.20,'#04122404'],[.32,'#06132712'],[.425,'#06132787'],[.532,'#081629dd'],[.68,'#061221f6'],[1,'#040e1aff']))
  group(dark,()=>rect(0,0,720,1280,linear(0,0,0,1060,[0,'#05142324'],[.29,'#081728ba'],[.63,'#051324aa'],[1,'#06121d44'])))
  light(643,829,585,423,'#23466848');light(6,1025,540,356,'#3855762d')
  const v=g.createRadialGradient(346,423,235,342,560,765)
  v.addColorStop(0,'#02081300');v.addColorStop(1,'#020814ac');rect(0,0,720,1280,v)
 })
 flurries(t,stage*.96,false)
 const glint=span(t,-.81,.12,.25,1.75)
 group(glint*.68,()=>{light(715,367,466,666,'#76c9ff6b');light(18,662,530,275,'#d5a0603c')})
}
// Video is composited through the clear window. Only the channel's banner and
// profile picture use the supplied texture. No player chrome, counts or comments.
const pink='#ff254f',ink='#121214'
function portrait(x,y,r){
 save(()=>{
  circle(x,y,r,'#16151e');g.clip()
  if(imageBank.channel){
   g.drawImage(imageBank.channel,45,620,190,190,x-r,y-r,r*2,r*2)
  }else{
   draw('logo',x-r,y-r,r*2,r*2)
  }
 })
}
function banner(){
 save(()=>{
  rr(65,374,532,146,12,'#12111a');g.clip()
  if(imageBank.channel){
   g.drawImage(imageBank.channel,44,286,992,272,65,374,532,146)
  }else{
   rect(65,374,532,146,linear(65,385,580,520,[0,'#170f38'],[.45,'#7e2080'],[1,'#ff3f63']))
   light(550,399,279,153,'#ffbd528e')
   for(let n=0;n<5;n++)circle(565,444,74+n*29,null,'#ffffff27',2)
   mark(171,447,74)
   txt('DramaWave',224,445,51,milk,'UI',700,-1.4,'left',302)
  }
 })
}
function iconRail(){
 const stroke=(y,d)=>shift(1,565,y,()=>{shape(d,'#fff',false,3.4)})
 save(()=>{
  shadow('#030718bf',5,0,1)
  stroke(432,'M0 19 C-13 9 -24 2 -20 -11 C-17 -21 -6 -21 0 -13 C6 -21 17 -21 20 -11 C24 2 13 9 0 19 Z')
  stroke(506,'M-19 16 Q-18 -6 -1 -7 L-1 -18 L21 -2 L-1 15 L-1 5 Q-12 5 -19 16 Z')
  stroke(578,'M-14 18 V-19 H14 V18 L0 8 Z')
  stroke(651,'M-14 -17 H14 Q19 -17 19 -12 V6 Q19 11 14 11 H2 L-7 19 V11 H-14 Q-19 11 -19 6 V-12 Q-19 -17 -14 -17 Z M-9 -6 H9 M-9 1 H3')
  rr(542,707,46,46,12,'#14151a','#fff',3.6)
  save(()=>{rr(544,709,42,42,10,'#14151a');g.clip();portrait(565,730,27)})
 })
}
// A pointing finger and its contact ring share the exact target in both views.
function press(t,hit,x,y,angle){
 const u=t-hit,arrive=at(u,-.65,-.21),release=at(u,.31,.67)
 const down=span(u,-.18,0,.095,.29)
 group(span(u,-.59,-.34,.37,.59),()=>{
  for(const dt of [0,.19]){
   const z=at(u,dt-.08,dt+.52)
   if(z>0&&z<1)circle(x,y,11+43*z,null,'rgba(255,37,79,'+(1-z)+')',5-3*z)
  }
 })
 shift(arrive*(1-release),x+25*(1-arrive+release),y+34*(1-arrive+release),()=>{
  g.rotate(angle)
  const s=1-.17*down
  g.scale(s,s)
  let d='M-7 50 L-7 7 C-7 -3 7 -3 7 7 L7 33 C7 24 21 24 21 34 L21 38 C21 29 35 30 35 40 L35 44 C35 37 48 37 48 47 L48 60 Q48 72 39 86 H0 C-5 77 -13 70 -23 58 L-32 47 C-37 39 -28 32 -20 38 L-7 50 Z'
  save(()=>{shadow('#0b0e2570',9,2,4);shape(d,'#fff',true)})
  shape(d,'#171722',false,3.5)
 })
}
function arrow(t,x,y,angle){
 shift(1,x,y,()=>{
  g.rotate(angle)
  g.translate(-4-6*Math.sin(10*t),0)
  const d='M-109 -13 Q-72 -27 -32 -9 L-32 -27 L0 0 L-39 19 L-35 3 Q-68 -15 -109 -13 Z'
  save(()=>{shadow('#20082099',6,1,3);shape(d,'#fff',false,7)})
  shape(d,pink,true)
 })
}
function feed(t){
 const opacity=span(t,1.84,2.16,3.68,3.99)
 if(!opacity)return
 // Punch through to the moving episode instead of showing unrelated footage.
 save(()=>{
  const y=18*(1-opacity)
  g.translate(-24*at(t,3.68,3.99),y)
  save(()=>{
   g.globalCompositeOperation='destination-out'
   group(opacity,()=>rr(45,357,572,440,26,'#000'))
  })
  group(opacity,()=>{
   save(()=>{
    rr(45,357,572,440,26,'#00000000');g.clip()
    rect(45,357,572,440,linear(0,357,0,797,[0,'#08081090'],[.30,'#14132618'],[.55,'#00010d5e'],[.86,'#05050bdf'],[1,'#010104f8']))
    rect(506,357,112,440,linear(506,0,618,0,[0,'#00000000'],[1,'#05041070']))
   })
   rr(45,357,572,440,26,null,'#e6e9ff57',2)
   shape('M92 386 L78 400 L92 414','#fff',false,4)
   txt('Shorts',115,398,29,'#fff','UI',700,-.8,'left')
   iconRail()
   const x=112,y=661
   portrait(x,y,35)
   circle(x,y,35,null,'#fff',1.6)
   txt(imageBank.channel?'@dramazone0210':'DramaWave',174,660,31,'#fff','UI',700,-.5,'left',333)
   txt(imageBank.channel?'DramaWave   #Shorts':'#DramaWave   #Shorts',204,726,24,'#fff','UI',500,0,'left',308)
   ln(69,780,593,780,'#ffffff60',3.2)
   ln(69,780,516,780,pink,3.4)
   circle(516,780,4.2,pink)
   group(span(t,2.12,2.46,3.65,3.86),()=>{
    const size=45+2*Math.cos(9*t)
    circle(x,y,size,null,'#fff',9)
    circle(x,y,size,null,pink,5.4)
    arrow(t,149,615,2.22)
   })
   press(t,3.08,121,685,-.46)
  })
 })
}
function profile(t){
 const p=span(t,3.78,4.07,5.75,6.05)
 shift(p,42*(1-p),0,()=>{
  rr(45,357,572,440,26,'#fff')
  banner()
  portrait(114,593,48)
  if(imageBank.channel){
   txt('Mundo de Series',184,552,41,ink,'Condensed',700,-.8,'left',381)
   txt('Cortas',184,596,41,ink,'Condensed',700,-.8,'left')
   txt('@dramazone0210',184,640,24,ink,'UI',600,-.35,'left')
   txt('Gracias por amar estas historias 💖',67,683,21,'#52525b','UI',500,-.2,'left',387)
  }else{
   txt('DramaWave',184,572,42,ink,'UI',700,-1.2,'left')
   txt('Shorts',184,623,25,'#54545b','UI',600,0,'left')
   txt('#DramaWave   #Shorts',67,683,22,'#52525b','UI',500,0,'left')
  }
  group(span(t,4.03,4.39,5.68,5.94),()=>{
   rr(59,709,414,65,15,'#fff2f5',pink,5)
   arrow(t,474,705,2.19)
  })
  shift(1,94,741,()=>{
   shape('M-5 9 H-10 A9 9 0 0 1 -10 -9 H-4 M5 -9 H10 A9 9 0 0 1 10 9 H4 M-7 0 H7',ink,false,3.5)
  })
  txt('ai.yingliangads.com/yt',126,739,30,ink,'UI',700,-.5,'left',327)
  press(t,5.22,454,754,-.63)
 })
}
function brand(y) {
  mark(C-102,y,46)
  txt('DramaWave',C+27,y,30,milk,'UI',700,-.65)
}
function progress(t) {
  const p=at(t,1.54,2.06)*(1-at(t,7.9,8.3))
  shift(p,0,-150*(1-at(t,5.78,6.18)),()=>{
    for(let i=0;i<3;i++) {
      const x=C+80*(i-1)
      const a=at(t,[1.54,3.74,5.81][i],[2.02,4.14,6.24][i])
      circle(x,379,5,'#95a5ba50')
      group(a,()=>{circle(x,379,5,gold);light(x,379,25,20,'#ffe2a564')})
      if(i>0){
        ln(x-67,379,x-13,379,'#ffffff42',1)
        ln(x-67,379,x-67+a*54,379,gold,1.4)
      }
    }
  })
}
function scene(t) {
  // All positions are inside the Shorts player's right and bottom safe areas.
  const a=span(t,-10,-9.5,-1.04,-.36)
  group(a,()=>{
    light(148,708,178,104,'#031124fd');light(149,712,160,96,'#081726cf')
    txt('C O D E',148,681,17,gold,'UI',700,1.85)
    ornament(148,758,87,1)
    shine(148+83*Math.sin((t+8.3)*1.7),758,8,.8)
  })
  const hero=span(t,-.58,.03,1.48,1.97)
  group(hero,()=>{
    light(C,714,329,203,'#efba542a')
    ornament(C,811,205,hero)
    shine(C-198+396*at(t,-.2,1.32),811,15,Math.sin(pi*at(t,-.2,1.32)))
  })
  feed(t)
  profile(t)
  const s=span(t,5.80,6.15,7.94,8.34)
  shift(s,0,15*(1-s),()=>{
    brand(596)
    rr(92,658,367,100,25,'#0d1524bd','#acccddbb',1.5)
    focus(92,658,367,100,25,t,.86)
    circle(138,706,13,null,'#bdd2de',3);ln(148,716,159,727,'#bdd2de',3)
    const q=at(t,7.19,7.47)
    shift(1,518,708,()=>{
      const scale=1+.05*q-.1*span(t,7.55,7.67,7.72,7.88)
      g.scale(scale,scale)
      light(0,0,104,104,'#ff315648')
      rr(-46,-50,92,100,24,linear(-42,-40,34,46,[0,'#fa4a7d'],[1,'#bc244e']))
      shape('M-16 0 H16 M3 -14 L17 0 L3 14',milk,false,4.7)
      group(q,()=>{rr(-53,-57,106,114,30,null,'#ffe3aa',1.8);shine(39,-54,10,.76)})
    })
    tap(t,7.68,535,725,0,.88)
  })
  group(span(t,8.1,8.5,9.5,9.8),()=>{
    light(C,748,339,207,'#efba5426')
    brand(492)
    ornament(C,813,202,1)
  })
  group(span(t,1.87,2.15,7.85,8.14),()=>{ornament(C,926,114,1)})
  progress(t)
  flurries(t,.69*at(t,-1.64,.22),true)
}
const out=document.createElement('canvas'),ctx=out.getContext('2d')
out.width=720;out.height=1280
window.plate=i=>{
 g.resetTransform()
 g.clearRect(0,0,el.width,el.height)
 g.setTransform(1.5,0,0,1.5,0,0)
 g.lineCap='round';g.lineJoin='round';g.imageSmoothingQuality='high'
 const t=(i-300)/30
 grade(t)
 scene(t)
 ctx.clearRect(0,0,720,1280)
 ctx.imageSmoothingQuality='high'
 ctx.drawImage(el,0,0,720,1280)
 return out.toDataURL('image/png').split(',')[1]
}

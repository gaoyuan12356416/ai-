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
function linkIcon(x,y,color){
 shift(1,x,y,()=>{
  g.rotate(-pi*.24)
  shape('M-3 9 H-8 a9 9 0 0 1 0 -18 H-3 M3 -9 H8 a9 9 0 0 1 0 18 H3 M-7 0 H7',color,false,3.1)
 })
}
function avatar(x,y,r) {
  circle(x,y,r,'#274460','#7a96b3',1.5)
  circle(x,y-r*.24,r*.32,'#e6eff5')
  save(()=>{circle(x,y,r-.5,'#ffffff00');g.clip()
    g.beginPath();g.ellipse(x,y+r*.92,r*.72,r*.60,0,0,TW);g.fillStyle='#e6eff5';g.fill()})
}
function brand(y) {
  mark(C-102,y,46)
  txt('DramaWave',C+27,y,30,milk,'UI',700,-.65)
}
function progress(t) {
  const p=at(t,1.54,2.06)*(1-at(t,7.9,8.3))
  group(p,()=>{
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
  // Thumbnail-free, generic YouTube channel illustration. Never imply an @handle.
  const v=span(t,1.84,2.19,3.70,4.04)
  shift(v,0,21*(1-v),()=>{
    light(258,649,310,161,'#32639c39')
    rr(101,597,460,135,26,'#0b182898','#aec3d12f',1.2)
    avatar(171,664,38)
    rr(238,640,137,14,7,'#f2f8ffff');rr(238,674,82,10,5,'#8897a8')
    rr(410,643,114,42,21,'#e0e9f2')
    shape('M468 653 V675 M457 664 H479','#243646',false,3)
    const hov=at(t,2.25,2.66)
    group(hov,()=>{circle(171,664,47,null,gold,2);shine(143,627,9,.9)})
    tap(t,3.08,185,678,0,1.16)
  })
  const p=span(t,3.79,4.12,5.74,6.03)
  shift(p,0,17*(1-p),()=>{
    avatar(173,602,39)
    rr(244,575,215,13,6.5,'#eff6ffff')
    rr(244,609,145,10,5,'#b7cbdcca')
    focus(112,671,438,83,21,t,at(t,4.1,4.44))
    linkIcon(155,712,gold)
    txt('DramaWave',197,712,33,'#fdf6dc','UI',600,-.2,'left',274)
    shape('M495 722 L515 702 M497 702 H515 V720',gold,false,3)
    let k=at(t,4.32,4.98)
    ln(197,737,197+181*k,737,gold,1.5);shine(197+181*k,737,9,Math.sin(pi*k))
    tap(t,5.23,343,722,0,1.04)
  })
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

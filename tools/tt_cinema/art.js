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
function tick(x,y,s,col){ln(x-s*.50,y,x-s*.13,y+s*.37,col,s*.13);ln(x-s*.13,y+s*.37,x+s*.55,y-s*.39,col,s*.13)}
function roundButton(t,a,x,y,w,label,field=false){
 const h=field?62:70
 shift(at(t,a-.24,a),0,9*(1-at(t,a-.24,a)),()=>{
  save(()=>{shadow('#0307139c',20,0,6);rr(x-w*.5,y-h*.5,w,h,h*.5,'#fcfcff')})
  txt(label,x,y,31,'#14202c','UI',650,0,'center',w-18)
 })
}
function heading(t,start,end,line,y=490,top=''){
 const amt=span(t,start,start+.255,end-.224,end)
 shift(amt,0,12*(1-at(t,start,start+.31))-10*at(t,end-.26,end),()=>{
  if(top)txt(top,C,y-60,18.5,gold,'UI',650,3.3)
  txt(line,C,y,59,milk,'Display',400,-1.2,'center',538)
 })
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
 const stage=at(t,-2,-.28)
 const dark=span(t,.55,2.9,13.6,15.88)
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
const baseY=721, cx=252;
function codeTitle(t){
 const lift=at(t,-1.15,.4),toLine=at(t,1.25,2.47)
 const x=mix(mix(167,C,lift),cx,toLine), y=mix(mix(729,790,lift),baseY,toLine)
 const a=span(t,-10,-9.5,9.42,10.11);

 group(a,()=>{
  group(1-lift,()=>{
   light(x,y-8,196,110,'#031124fa')
   light(x,y-18,142,96,'#0a1726bd')
   shadow('#050b16ee',6,0,2)
   group(1-at(t,-1.07,-.64),()=>txt('C O D E',x,y-43,17.5,'#fff0cd','UI',700,1.35))
  })
  const title=span(t,-.64,.1,1.08,1.72)
  shift(title,0,16*(1-lift)-toLine*48,()=>{
   txt('Keep watching',C,674,71,milk,'Slant',400,-1.4,'center',525)
  })
  group(1-toLine,()=>{
   light(x,y+8,230*lift,116*lift,'#efba5426')
   const len=mix(83,182,lift)
   ornament(x,y+mix(35,103,lift),len,1-toLine)
   const p=at(t,-.40,.92)
   shine(x+len*(2*p-1),y+mix(35,103,lift),13,Math.sin(p*pi))
  })
  // The job-specific code and account are drawn once by the worker.
 })
}
function loupe(x,y,col){circle(x-3,y-3,11,null,col,3.6);ln(x+5,y+5,x+15,y+15,col,3.6)}
function brackets(x,y,a){
 shift(a,x,y,()=>{
  for(const d of [-1,1]){
   save(()=>{g.scale(d,1);shape('M80 -22 L91 -22 L91 22 L80 22 Q84 19 84 -2 Q84 -17 80 -22 Z','#f5f7fe',true)})
  }
 })
}
function circled(t){
 const p=at(t,5.65,6.72),alpha=span(t,5.57,5.82,6.68,7.13);
 shift(alpha,cx,baseY,()=>{
  g.rotate(-.07)
  let start=-2.18,angle=start+TW*1.044*p
  save(()=>{shadow('#f6d28fe6',10,0,0);g.beginPath();g.ellipse(0,0,109,48,0,start,angle);g.strokeStyle='#ffebbd';g.lineWidth=4;g.stroke()})
  const xx=109*Math.cos(angle),yy=48*Math.sin(angle);
  light(xx,yy,38,38,'#ffdb8ca6');circle(xx,yy,8,'#fffbde')
 })
}
function selection(t){
 const q=span(t,7.41,7.72,8.43,8.84)
 group(q,()=>{
  const w=147*at(t,7.38,7.72)
  rr(cx-74,baseY-31,w,62,2,'#347ec3c4')
  for(const d of [-1,1]){
   const x=cx-74+(d>0?w:0),y=baseY+31*d
   ln(x,baseY-d*31,x,y,'#9bcefd',2.2);circle(x,y+6*d,7,'#8dc6ff')
  }
 })
}
function caption(t){
 const vis=span(t,1.75,2.39,9.45,10.05), k=at(t,1.43,2.43)
 const home=span(t,3.45,4.14,5.46,6.18)
 const dist=span(t,5.2,5.76,8.53,9.13)
 const popup=span(t,6.36,6.77,8.61,8.99)
 const bio=at(t,9.37,10.45)
 group(vis,()=>{
  light(C,710,464,260,'#08132384')
  const y=baseY+(1-k)*26
  group(1-.66*dist,()=>{
   loupe(115,y,'#d6e5f4')
   txt('Open the link in my bio to watch.',99,y+84,28.5,'#dae2ed','UI',500,0,'left',470)
  })
  brackets(cx,y,(1-.65*dist)*at(t,2.19,2.50))
  const f=span(t,2.35,2.78,3.79,4.34)
  group(f,()=>{
   const q=at(t,2.41,3.25)
   light(cx,y,173,71,'#f8c57d47')
   ln(cx-87,y+34,cx-87+174*q,y+34,gold,1.95)
   shine(cx-87+174*q,y+34,10,Math.sin(q*pi))
  })
  group(home,()=>{
   const p=at(t,4.48,5.40)
   const y=922+12*(1-home)
   ln(87,y-43,576,y-43,linear(87,0,576,0,[0,'#e3eeff00'],[.5,'#d5e0fa3c'],[1,'#e3eeff00']),.9)
   group(p,()=>light(C,y,208,62,'#ffe2a739'))
   rr(C-105,y-5,210,10,5,milk)
   tap(t,4.66,C,y,.74,1.07)
  })
  selection(t)
 })
 const h=span(t,1.76,2.42,11.60,11.97)*(1-popup)*(1-.63*dist)
 group(h,()=>{
  const q=at(t,9.71,10.54)
  const v=638+21*(1-k)
  const apart=at(t,9.62,10.12),x=mix(123,C,at(t,9.92,10.61)),y=mix(v,592,apart)
  const sel=span(t,8.89,9.25,9.54,9.77)
  group(sel,()=>{light(182,636,217,72,'#f4c7823a');circle(x,y,36,null,'#ffdd99',1.6)})
  circle(x,y,30+17*q,'#ffffff17','#ffffff5c',1)
  mark(x,y,47+30*q)
  tap(t,9.49,136,648,0,.95)
 })
 circled(t)
 group(span(t,6.73,6.97,7.30,7.46),()=>{
  roundButton(t,6.95,cx,618,244,'Select text')
  tap(t,7.28,333,638,0,.87)
 })
 group(span(t,7.46,7.66,8.31,8.57),()=>{
  roundButton(t,7.65,289,618,376,'')
  txt('Copy',179,618,32,navy,'UI',650)
  ln(262,601,262,635,'#9ca5b6',1)
  txt('Translate',366,618,29,'#43526b','UI',500)
  tap(t,8.22,226,638,0,.88)
 })
 const copied=span(t,8.24,8.5,8.86,9.07)
 shift(copied,0,8*(1-copied),()=>{
  circle(287,883,15,gold)
  tick(287,883,13,navy)
  txt('Copied',319,883,27,pearl,'UI',600,0,'left')
 })
}
function linkIcon(x,y,color){
 shift(1,x,y,()=>{
  g.rotate(-pi*.24)
  shape('M-3 9 H-8 a9 9 0 0 1 0 -18 H-3 M3 -9 H8 a9 9 0 0 1 0 18 H3 M-7 0 H7',color,false,3.1)
 })
}
function profile(t){
 const p=span(t,10,10.61,11.60,11.98)
 shift(p,0,20*(1-p),()=>{
  light(C,780,296,109,'#c2dcff18')
  linkIcon(158,773,gold)
  txt('ai.yingliangads.com',193,773,33,pearl,'UI',600,-.32,'left',335)
  const prog=at(t,10.32,11.04)
  ln(193,800,193+292*prog,800,'#dabc88a9',1.6)
  shine(193+292*prog,800,9,Math.sin(pi*prog))
  tap(t,11.43,456,788,0,1.03)
 })
}
function site(t){
 const a=span(t,11.98,12.31,14.85,15.17)
 const pasted=at(t,12.93,13.22)
 const lens=span(t,12.25,12.58,12.98,13.22)
 const q=span(t,14.09,14.5,14.89,15.24)
 shift(a,0,19*(1-a),()=>{
  group(at(t,13.17,13.53),()=>{
   mark(245,600,44)
   txt('DramaWave',282,600,29,milk,'UI',700,-.6,'left')
  })
  rr(76,686,407,96,25,'#0d1524e9','#bbcfe299',1.8)
  focus(76,686,407,96,25,t,(.42+.57*lens)*(1-q))
  group(1-pasted,()=>{
   txt('4-character code',111,733,30,'#bfcede','UI',500,0,'left')
   ln(102,713,102,757,'#ffde98',2.7)
  })
  shift(pasted,0,5*(1-pasted),()=>{
   group((1-q)*(.53+.47*Math.cos(t*7)),()=>ln(253,709,253,759,gold,2.2))
   ln(424,725,442,743,'#d2ccdb',2.8)
   ln(424,743,442,725,'#d2ccdb',2.8)
  })
  const hit=span(t,14.58,14.81,14.87,15.16)
  shift(1,543,734,()=>{
   g.scale(1+.055*q-.08*hit,1+.055*q-.08*hit)
   light(0,0,89,89,'#fd296237')
   rr(-45,-48,90,96,24,linear(-40,-40,33,42,[0,'#eb416c'],[1,'#c72756']))
   shape('M-16 0 H16 M3 -14 L17 0 L3 14',milk,false,4.7)
   group(q,()=>{rr(-52,-55,104,110,30,null,'#ffe3aa',1.8);shine(38,-52,9,.78)})
  })
  shift(lens,0,(1-lens)*15,()=>{
   roundButton(t,12.48,179,624,182,'Paste',true)
   shape('M165 650 L179 665 L193 650 Z','#fcfcff',true)
   tap(t,12.88,237,639,0,.85)
  })
  group(span(t,12.72,13.14,14.15,14.52),()=>txt('Or type all four characters',C,853,28,pearl,'UI',500))
  tap(t,14.77,562,761,0,.95)
 })
}
function credits(t){
 const headline=at(t,15.14,15.62)
 shift(headline,0,22*(1-headline),()=>{
  txt('The story',C,660,66,milk,'Display',400,-.85)
  txt('continues',C,745,86,metal(745,74),'Slant',400,-1.8)
 })
 const rise=at(t,15.31,15.81),hit=span(t,16.10,16.27,16.37,16.72)
 shift(rise,C,883+17*(1-rise),()=>{
  light(0,0,318,134,'#ffdc941e')
  g.scale(1-.036*hit,1-.036*hit)
  save(()=>{shadow('#030614a3',27,0,9);rr(-220,-44,440,88,44,linear(0,-44,0,44,[0,'#fff2d6'],[1,'#ffdb9c']),'#fff3d3',1.4)})
  shape('M-165 -13 C-165 -17 -161 -19 -157 -16 L-137 -3 Q-132 0 -137 4 L-157 17 Q-165 21 -165 13 Z',navy,true)
  txt('Continue watching',22,0,32,navy,'UI',700,-.4,'center',309)
 })
 group(rise,()=>{
  const p=sat((t-16.23)/.79)
  if(p>0&&p<1)rr(C-220-18*p,883-44-18*p,440+36*p,88+36*p,54+p*10,null,'rgba(255,231,175,'+(.95*(1-p)**2)+')',1.9)
  tap(t,16.24,496,910,0,1.1)
 })
}
function renderOverlay(t){
 if(t<-10.34)return
 if(t<12.32){caption(t);codeTitle(t);profile(t)}

 const note=(a,b,label,y=429)=>group(span(t,a,a+.32,b-.24,b),()=>txt(label,C,y,20,gold,'UI',650,3,'center',522))
 note(1.52,3.72,'FIRST LINE OF THE CAPTION')
 note(3.72,8.92,'ANDROID  ·  CIRCLE TO SEARCH')
 note(8.92,12.0,'TIKTOK',429-28*at(t,10.07,10.46))
 heading(t,1.55,3.72,'Find the code',491)
 heading(t,3.72,5.62,'Hold the home bar',491)
 heading(t,5.62,6.91,'Circle the code',491)
 heading(t,6.91,8.92,'Select and copy',491)
 heading(t,8.92,10.24,'Open my profile',491)
 heading(t,10.24,12.0,'Tap the link in bio',463)
 heading(t,12.0,14.05,'Paste the code',475)
 heading(t,14.05,15.14,'Tap the arrow',475)
 if(t>=11.77)site(t)
 if(t>14.93)credits(t)
 flurries(t,.59*at(t,-1.64,.22),true)
 group(at(t,17.02,17.49)*.89,()=>rect(0,0,W,H,'#030a14'))
}
// A 10 s live reminder plus a 17.5 s tutorial. No clips or account data are baked in.
const out=document.createElement('canvas'),ctx=out.getContext('2d')
out.width=720;out.height=1280
window.plate=i=>{
 g.resetTransform()
 g.clearRect(0,0,el.width,el.height)
 g.setTransform(1.5,0,0,1.5,0,0)
 g.lineCap='round';g.lineJoin='round';g.imageSmoothingQuality='high'
 const t=(i-300)/30
 grade(t)
 renderOverlay(t)
 ctx.clearRect(0,0,720,1280)
 ctx.imageSmoothingQuality='high'
 ctx.drawImage(el,0,0,720,1280)
 return out.toDataURL('image/png').split(',')[1]
}

// Board coordinates stay in KiCad millimetres, including when looking through the bottom.
const $=id=>document.getElementById(id);
const line=(ctx,a,b)=>{ctx.beginPath();ctx.moveTo(...a);ctx.lineTo(...b);ctx.stroke();};
const dot=(ctx,p,r)=>{ctx.beginPath();ctx.arc(p[0],p[1],r,0,Math.PI*2);ctx.fill();};
const distance=(p,q)=>Math.hypot(p[0]-q[0],p[1]-q[1]);
function polygon(s){
  const path=new Path2D();
  for(const ring of [s.shell,...s.holes]){
    if(!ring.length)continue;
    path.moveTo(...ring[0]);
    for(const p of ring.slice(1))path.lineTo(...p);
    path.closePath();
  }
  return path;
}
function wire({a,b,mid}){
  const path=new Path2D();path.moveTo(...a);
  if(mid){
    const [x,y]=a, u=mid[0]-x,v=mid[1]-y,s=b[0]-x,t=b[1]-y;
    const d=2*(u*t-v*s),m=u*u+v*v,n=s*s+t*t;
    if(Math.abs(d)>1e-10){
      const cx=x+(t*m-v*n)/d,cy=y+(u*n-s*m)/d;
      const angle=p=>Math.atan2(p[1]-cy,p[0]-cx);
      path.arc(cx,cy,Math.hypot(x-cx,y-cy),angle(a),angle(b),d<0);
      return path;
    }
  }
  path.lineTo(...b);return path;
}
function arrow(ctx,a,b,S){
  const [x,y]=[(a[0]+b[0])/2,(a[1]+b[1])/2];
  ctx.save();ctx.translate(x,y);ctx.rotate(Math.atan2(b[1]-a[1],b[0]-a[0]));
  ctx.beginPath();ctx.moveTo(-5/S,-4/S);ctx.lineTo(3/S,0);ctx.lineTo(-5/S,4/S);
  ctx.strokeStyle='#fff5c1';ctx.lineWidth=2.2/S;ctx.stroke();ctx.restore();
}

export function layout(cu,host,actions){
  const canvas=document.createElement('canvas');canvas.id='plan';canvas.hidden=true;host.prepend(canvas);
  const ctx=canvas.getContext('2d'),test=document.createElement('canvas').getContext('2d');
  test.lineCap='round';
  const [x0,y0,x1,y1]=cu.bounds,W=x1-x0,H=y1-y0;
  let k=1,cx=0,cy=0,fit=true,flip=1,net='',solo=false,current=0,measure=false,points=[],hover,drag,frame=0;
  const silk={},outline=cu.outline.map(polygon);
  const extras={zone:true,pad:true,via:true,F:true,B:false};
  const layers=cu.layers.map((name,i)=>({
    name,i,color:i===0?'#fc505a':i===cu.layers.length-1?'#4386fc':['#ff9d33','#28cf8d','#ee7cc3','#6cdae8'][i%4===0?3:(i-1)%4],
    visible:true,alpha:(i===0?100:i===cu.layers.length-1?86:65),
    wires:cu.tracks.filter(w=>w.layer===name).map(w=>({...w,path:wire(w)})),
    areas:cu.shapes.filter(z=>z.layer===name).map(z=>({...z,path:polygon(z)})),
    pads:cu.ports.filter(p=>p.layers[name]).map(p=>({...p,paths:p.layers[name].map(polygon)})),
    vias:cu.vias.filter(v=>v.layers.includes(name))
  }));
  const redraw=()=>{if(!frame)frame=requestAnimationFrame(()=>{frame=0;if(!canvas.hidden)paint();});};
  function change(){
    $('layerCount').textContent=layers.filter(l=>l.visible).length+' / '+layers.length+' 层';
    for(const l of layers){
      l.box.checked=l.visible;l.btn.setAttribute('aria-pressed',l.i===current);
      l.slider.value=l.alpha;l.number.textContent=l.alpha+'%';
    }
    $('soloCu').setAttribute('aria-pressed',solo);
    $('allCu').setAttribute('aria-pressed',!solo&&layers.every(l=>l.visible));
    redraw();actions.layersChanged();
  }
  function setCurrent(i){
    current=i;
    if(solo)for(const l of layers)l.visible=l.i===i;
    else layers[i].visible=true;
    change();
  }
  for(const l of layers){
    const row=document.createElement('div');
    const box=l.box=document.createElement('input');box.type='checkbox';box.ariaLabel='显示 '+l.name;
    box.onchange=()=>{solo=false;l.visible=box.checked;if(l.visible)current=l.i;change();};
    const btn=l.btn=document.createElement('button'),swatch=document.createElement('i');
    swatch.style.background=l.color;btn.append(swatch,l.name);btn.title='置顶并显示 '+l.name;btn.onclick=()=>setCurrent(l.i);
    const slider=l.slider=document.createElement('input');slider.type='range';slider.ariaLabel=l.name+' 不透明度';
    slider.oninput=()=>{l.alpha=Number(slider.value);change();};
    l.number=document.createElement('small');
    row.append(box,btn,slider,l.number);$('layerList').append(row);
  }
  for(const [key,title,color] of [['zone','覆铜','#92afbd'],['pad','焊盘','#fbc34c'],['via','过孔','#c387ff'],['F','顶丝印','#a3b1c0'],['B','底丝印','#86bbc4']]){
    if(key==='F'||key==='B'){
      if(!cu.silk?.[key])continue;
      const img=silk[key]=new Image();img.onload=()=>{redraw();actions.layersChanged();};
      img.src='data:image/svg+xml;base64,'+cu.silk[key];
    }
    const row=document.createElement('label'),box=document.createElement('input'),i=document.createElement('i');
    box.type='checkbox';box.checked=extras[key];i.style.background=color;
    box.onchange=()=>{extras[key]=box.checked;change();};
    row.append(box,i,title);$('extras').append(row);
  }
  $('allCu').onclick=()=>{solo=false;layers.forEach(l=>l.visible=true);change();};
  $('soloCu').onclick=()=>{solo=true;setCurrent(current);};
  $('resetCu').onclick=()=>{layers.forEach(l=>l.alpha=l.i===current?100:80);$('allCu').click();setNet('');};
  $('network').add(new Option('全部网络',''));
  const nets=new Set([...cu.tracks,...cu.ports,...cu.vias,...cu.shapes].map(w=>w.net).filter(Boolean));
  for(const name of [...nets].sort())$('network').add(new Option(name,name));
  function setNet(name,info=''){
    net=name||'';$('network').value=net;
    $('trackInfo').textContent=info||(!net?'':cu.tracks.filter(t=>t.net===net).length+' 段走线　'+cu.vias.filter(v=>v.net===net).length+' 个过孔');
    if(net&&actions.path())actions.clearLoop();
    if(!measure)actions.hint(net?'高亮网络　'+net:'2D 布局',info||$('trackInfo').textContent||'点选器件或走线　拖动平移　滚轮缩放');
    change();
  }
  $('network').onchange=()=>setNet($('network').value);
  $('unpick').onclick=()=>setNet('');
  const stack=()=>layers.filter(l=>l.visible&&l.alpha).sort((a,b)=>(a.i===current?-1:b.i===current?1:a.i-b.i));
  function drawLayer(g,l,asTexture=false){
    const active=!asTexture&&actions.path()?.edges?.length;
    const alpha=item=>(asTexture?1:l.alpha/100)*(net&&net!==item.net ? .09 : active ? .18 : 1);
    const color=(item,col)=>net&&item.net===net?'#7dfffb':col;
    g.save();g.lineJoin='round';g.lineCap='round';
    if(extras.zone)for(const z of l.areas){
      g.globalAlpha=alpha(z)*.44;g.fillStyle=color(z,l.color);g.fill(z.path,'evenodd');
    }
    for(const w of l.wires){
      g.globalAlpha=alpha(w);g.lineWidth=w.width;g.strokeStyle=color(w,l.color);g.stroke(w.path);
    }
    if(extras.pad)for(const p of l.pads){
      g.globalAlpha=alpha(p);g.fillStyle=color(p,'#ffcf69');
      for(const path of p.paths)g.fill(path,'evenodd');
      if(p.drill_mm>0){g.fillStyle='#0a1422';dot(g,p.at,p.drill_mm/2);}
    }
    if(extras.via)for(const v of l.vias){
      g.globalAlpha=alpha(v);g.fillStyle=color(v,'#ca8aff');dot(g,v.at,v.diameters[l.name]/2);
      g.fillStyle='#0a1422';dot(g,v.at,v.drill_mm/2);
    }
    g.restore();
  }
  function board(g,texture=false){
    g.save();g.strokeStyle=texture?'#8caecb':'#adc2cd';g.fillStyle=texture?'#18374b':'#192b3e';g.lineWidth=texture?.14:1.4/k;
    if(outline.length)for(const p of outline){g.fill(p,'evenodd');g.stroke(p);}
    else{g.setLineDash([1,1]);g.strokeRect(x0,y0,W,H);}
    g.restore();
  }
  function drawSilk(g,side){
    const img=silk[side];
    if(extras[side]&&img?.naturalWidth){
      g.save();g.globalAlpha=(net||actions.path())?.23:.92;g.drawImage(img,x0,y0,W,H);g.restore();
    }
  }
  function texture(l){
    const c=document.createElement('canvas'),s=Math.min(22,2048/Math.max(W,H));
    c.width=Math.ceil(W*s);c.height=Math.ceil(H*s);
    const g=c.getContext('2d');g.scale(s,s);g.translate(-x0,-y0);board(g,true);drawLayer(g,l,true);
    if(l.i===0)drawSilk(g,'F');
    if(l.i===layers.length-1)drawSilk(g,'B');
    return c;
  }
  function zoomTo(part){
    const r=host.getBoundingClientRect();
    fit=!part?.at;
    k=Math.max(.01,Math.min((r.width-50)/(fit?W:34),(r.height-158)/(fit?H:24)));
    cx=part?.at?.[0]??(x1+x0)/2;cy=part?.at?.[1]??(y1+y0)/2;redraw();
  }
  function focusLoop(){
    const pairs=actions.path()?.edges||[];
    if(!pairs.length){zoomTo();return;}
    const box=[Infinity,Infinity,-Infinity,-Infinity];
    for(const pair of pairs)for(const [x,y] of pair){
      box[0]=Math.min(x,box[0]);box[1]=Math.min(y,box[1]);
      box[2]=Math.max(x,box[2]);box[3]=Math.max(y,box[3]);
    }
    cx=(box[2]+box[0])/2;cy=(box[3]+box[1])/2;fit=false;
    k=Math.max(.01,Math.min((host.clientWidth-70)/(box[2]-box[0]+14),
                          (host.clientHeight-155)/(box[3]-box[1]+12)));
    redraw();
  }
  const local=(x,y)=>[(x-canvas.clientWidth/2)/(k*flip)+cx,(y-canvas.clientHeight/2)/k+cy];
  const screen=p=>[(p[0]-cx)*k*flip+canvas.clientWidth/2,(p[1]-cy)*k+canvas.clientHeight/2];
  function paint(){
    const d=Math.min(devicePixelRatio,2),w=canvas.clientWidth,h=canvas.clientHeight;
    if(!w||!h)return;
    if(canvas.width!==Math.round(w*d)||canvas.height!==Math.round(h*d)){
      canvas.width=Math.round(w*d);canvas.height=Math.round(h*d);
      if(fit)zoomTo();
    }
    ctx.setTransform(d,0,0,d,0,0);ctx.fillStyle='#0b1929';ctx.fillRect(0,0,w,h);
    const step=10**Math.floor(Math.log10(110/k));
    const unit=step*(step*k<22?5:step*k<50?2:1);
    $('scale').textContent=Number(unit.toPrecision(4))+' mm';$('scale').style.width=unit*k+'px';
    const [ox,oy]=screen([0,0]);
    ctx.fillStyle='#24384c';
    for(let x=ox%(k*unit);x<w;x+=k*unit)for(let y=oy%(k*unit);y<h;y+=k*unit)ctx.fillRect(x,y,1.5,1.5);
    ctx.save();ctx.translate(ox,oy);ctx.scale(flip*k,k);board(ctx);
    const visible=stack();
    for(const l of visible.reverse())drawLayer(ctx,l);
    drawSilk(ctx,'F');drawSilk(ctx,'B');
    const path=actions.path();
    if(path){
      ctx.strokeStyle='#ff8e20';ctx.lineWidth=4/k;ctx.lineCap='round';
      for(const [a,b] of path.edges)line(ctx,a.slice(0,2),b.slice(0,2));
      for(const [a,b] of path.edges){
        if(a[2]!==b[2]){ctx.fillStyle='#fddb87';dot(ctx,a,5/k);ctx.fillStyle='#6b4110';dot(ctx,a,2.4/k);}
        else if(distance(a,b)*k>14)arrow(ctx,a,b,k);
      }
    }
    const sel=actions.selected();
    if(sel?.at&&!path){
      ctx.strokeStyle='#59f3e1';ctx.lineWidth=2/k;
      for(const l of visible)for(const p of l.pads)if(p.owner===sel.ref)for(const shape of p.paths)ctx.stroke(shape);
    }
    const q=points[1]||hover;
    if(measure&&points[0]&&q){
      ctx.lineWidth=2/k;ctx.strokeStyle='#e3faff';ctx.fillStyle='#58ffe0';
      line(ctx,points[0],q);dot(ctx,points[0],4/k);dot(ctx,q,4/k);
    }
    ctx.restore();
    function tag(p,t,color){
      const [x,y]=screen(p);
      ctx.font='bold 13px Segoe UI, sans-serif';ctx.fillStyle=color;
      const len=ctx.measureText(t).width;
      ctx.fillRect(x-len/2-7,y-34,len+14,21);ctx.fillStyle='#10243b';ctx.fillText(t,x-len/2,y-19);
    }
    if(path&&!measure){
      const endpoints=new Set((path.ports||[]).flat());
      for(const pad of cu.ports){
        if(!endpoints.has(pad.ref))continue;
        const [x,y]=screen(pad.at);
        ctx.strokeStyle='#ffe5ab';ctx.lineWidth=2;ctx.beginPath();ctx.arc(x,y,6,0,Math.PI*2);ctx.stroke();
        tag(pad.at,pad.ref,'#ffd595');
      }
    }else if(sel?.at&&!measure){
      const [x,y]=screen(sel.at);ctx.strokeStyle='#6dffe5';ctx.lineWidth=2;
      ctx.beginPath();ctx.arc(x,y,10,0,2*Math.PI);ctx.stroke();tag(sel.at,sel.ref,'#6dffe5');
    }
    if(measure&&points.length&&q)tag(q,distance(points[0],q).toFixed(3)+' mm','#effaff');
  }
  function pick(p){
    test.lineCap='round';
    for(const l of stack()){
      const via=extras.via&&l.vias.find(v=>distance(p,v.at)<Math.max(4/k,v.diameters[l.name]/2));
      if(via){setNet(via.net,'过孔　孔径 '+via.drill_mm+' mm　·　'+via.layers.join(' / '));return;}
      const pad=extras.pad&&l.pads.find(z=>z.paths.some(path=>test.isPointInPath(path,...p,'evenodd')));
      if(pad){setNet(pad.net,pad.ref+'　'+pad.size.join(' × ')+' mm');actions.pick(pad.owner);return;}
      const w=l.wires.find(w=>{test.lineWidth=Math.max(w.width,5/k);return test.isPointInStroke(w.path,...p);});
      if(w){setNet(w.net,l.name+'　线宽 '+w.width+' mm');return;}
    }
    const near=cu.footprints.filter(f=>distance(f.at,p)<Math.max(.8,9/k)).sort((a,b)=>distance(a.at,p)-distance(b.at,p))[0];
    if(near){actions.pick(near.ref);return;}
    for(const l of stack()){
      const zone=extras.zone&&l.areas.find(z=>test.isPointInPath(z.path,...p,'evenodd'));
      if(zone){setNet(zone.net,l.name+'　覆铜');return;}
    }
    if(net)setNet('');
  }
  canvas.oncontextmenu=e=>e.preventDefault();
  canvas.onwheel=e=>{
    e.preventDefault();const p=local(e.offsetX,e.offsetY);fit=false;
    k=Math.max(.04,Math.min(2000,k*Math.exp(-Math.sign(e.deltaY)*.16)));
    const q=local(e.offsetX,e.offsetY);cx+=p[0]-q[0];cy+=p[1]-q[1];redraw();
  };
  canvas.onpointerdown=e=>{
    canvas.setPointerCapture(e.pointerId);
    drag={x:e.offsetX,y:e.offsetY,cx,cy,moved:false};
  };
  canvas.onpointermove=e=>{
    if(drag){
      const dx=e.offsetX-drag.x,dy=e.offsetY-drag.y;
      if(Math.hypot(dx,dy)>3)drag.moved=true;
      if(drag.moved){cx=drag.cx-dx/(flip*k);cy=drag.cy-dy/k;fit=false;redraw();}
    }
    if(measure&&points.length===1){
      hover=local(e.offsetX,e.offsetY);redraw();
    }
  };
  canvas.onpointercancel=()=>drag=null;
  canvas.onpointerup=e=>{
    const click=drag&&!drag.moved&&e.button===0;drag=null;if(!click)return;
    const p=local(e.offsetX,e.offsetY);
    if(!measure){pick(p);return;}
    if(points.length===2)points=[];
    points.push(p);hover=p;
    if(points.length===2){
      const [a,b]=points;
      actions.hint('平面距离　'+distance(a,b).toFixed(3)+' mm','ΔX '+(b[0]-a[0]).toFixed(3)+' mm　ΔY '+(b[1]-a[1]).toFixed(3)+' mm　·　单击重新测量');
    }else actions.hint('已选起点','单击终点　·　拖动平移　·　Esc 退出');
    redraw();
  };
  $('measure').onclick=()=>{
    measure=!measure;points=[];canvas.style.cursor=measure?'crosshair':'grab';
    $('measure').setAttribute('aria-pressed',measure);
    if(measure)actions.hint('测量平面距离','单击起点和终点　·　单位 mm　·　Esc 退出');
    else actions.restore();
    redraw();
  };
  window.addEventListener('keydown',e=>{if(e.key==='Escape'&&measure)$('measure').click();});
  new ResizeObserver(redraw).observe(host);
  change();
  return {canvas,texture,layers,redraw,zoomTo,focusLoop,resetNet:()=>{if(net)setNet('');},
    show(on){canvas.hidden=!on;if(!on&&measure)$('measure').click();if(on)redraw();},
    face(side){
      flip=side==='bottom'?-1:1;
      for(const [i,key] of ['zone','pad','via','F','B'].entries()){
        const input=$('extras').querySelectorAll('input')[i];
        if(input&&i>=3)input.checked=extras[key]=key===(flip===1?'F':'B');
      }
      setCurrent(flip===1?0:layers.length-1);zoomTo();
    }
  };
}

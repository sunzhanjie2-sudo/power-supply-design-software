import * as T from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { buildWindingPaths } from '../transformer_preview/winding_paths.js';
import { conductorGeometry } from '../transformer_preview/conductor.js';
import { layout } from './layout.js';

const $ = id => document.getElementById(id);
const data=JSON.parse($('data').textContent), host=$('viewport'), V=T.Vector3;
const parts=new Map(data.parts.map(p=>[p.ref,p])), native=new Map(), list=new Map();
const bridge=window.chrome?.webview, cu=data.copper, coils=[], substrate=new Set();
const expansion=new T.Group();
let mode='3d',plan,board,layerFrame=0,configured=false;
const poses=new Map();
const flat=()=>mode==='2d'||mode==='loops';
const path=()=>data.paths[$('loop').value];
const post=msg=>bridge?.postMessage(JSON.stringify(msg));
const hint=(a,b)=>{set('callout',a);set('detail',b);};
document.body.classList.toggle('embedded',!!bridge);
let renderer,camera,controls,center,span,selected,assembled=false,frame=0;
const scene=new T.Scene(), cores=[], marks=new T.Group(), trace=new T.Group(), heat=new T.Group();
const marker=new T.Group(), pickables=[];
scene.add(marker,heat,marks,trace,expansion);
const set=(id,text)=>$(id).textContent=text;
function error(e){$('wait').hidden=false;set('wait','无法预览。'+e.message);post({type:'error',message:e.message});console.error(e);}
function draw(){
  if(flat()){plan?.redraw();return;}
  if(renderer&&camera&&!frame)frame=requestAnimationFrame(()=>{frame=0;if(!flat())renderer.render(scene,camera);});
}
function clear(group){for(const m of group.children){m.geometry.dispose();m.material.dispose();}group.clear();}
function place(p){return new V(p.at[0],p.layer==='B.Cu'?-.25:1.9,p.at[1]);}
function label(id,title,sub){
  const b=document.createElement('b');b.textContent=title;
  $(id).replaceChildren(b,document.createElement('br'),document.createTextNode(sub));
}
function ring(group,p,color,radius,solid=false){
  const g=new T.RingGeometry(solid?0:radius*.79,radius,36);
  const m=new T.Mesh(g,new T.MeshBasicMaterial({color,side:T.DoubleSide,depthTest:false,depthWrite:false,transparent:true}));
  m.position.copy(place(p));m.rotation.x=-Math.PI/2;m.renderOrder=group===marker?9:7;
  m.userData.ref=p.ref;group.add(m);
}
function transformer(t,p){
  const group=new T.Group(),gap=t.gap_mm||0;
  for(const part of t.core_mesh.parts){
    const g=new T.BufferGeometry();
    g.setAttribute('position',new T.Float32BufferAttribute(part.positions,3));
    if(part.indices?.length)g.setIndex(part.indices);
    if(part.normals?.length)g.setAttribute('normal',new T.Float32BufferAttribute(part.normals,3));
    else g.computeVertexNormals();
    const m=new T.Mesh(g,new T.MeshStandardMaterial({color:0x3b5473,roughness:.64,transparent:true,depthWrite:false,side:T.DoubleSide}));
    m.position.set(...part.position_mm);
    if(t.gap_kind==='spacer')m.position.z+=part.half*gap/2;
    if(t.gap_kind==='center_leg_ground'&&part.role==='center'){
      g.computeBoundingBox();
      const cut=gap/(t.core.template==='ei_rect'?1:2),height=g.boundingBox.max.z-g.boundingBox.min.z;
      if(cut>=height)throw Error('中柱气隙超出模型');
      m.scale.z=1-cut/height;m.position.z+=part.half*cut/2;
    }
    cores.push(m);group.add(m);
  }
  const paths=buildWindingPaths(t,32);
  for(const track of [...paths.tracks,...paths.links]){
    const mat=new T.MeshStandardMaterial({color:track.winding.color,roughness:.36,metalness:.23,side:T.DoubleSide});
    const mesh=new T.Mesh(conductorGeometry(track.samples,10),mat);
    coils.push(mesh);group.add(mesh);
  }
  group.rotation.order='YXZ';group.rotation.x=-Math.PI/2;group.rotation.y=p.angle*Math.PI/180;
  group.position.set(p.at[0],0,p.at[1]);
  if(p.layer==='B.Cu')group.rotation.x=Math.PI/2;
  const box=new T.Box3().setFromObject(group);
  group.position.y=p.layer==='B.Cu'?-.05-box.max.y:(cu?.thickness_mm||1.6)-box.min.y;
  group.name=p.ref;scene.add(group);assembled=true;return group;
}
function view(kind,p){
  if(flat()){
    if(kind==='top'||kind==='bottom')plan.face(kind);
    else plan.zoomTo(kind==='zoom'?p:null);
    return;
  }
  if(!camera)return;
  const close=kind==='zoom'&&p?.at, bottom=kind==='bottom'||(close&&p.layer==='B.Cu');
  const target=close?place(p):center.clone();
  let extent=span;
  if(close){
    const obj=native.get(p.ref);
    const box=obj&&new T.Box3().setFromObject(obj);
    if(box&&!box.isEmpty())box.getCenter(target);
    extent=Math.max(26,box?.getSize(new V()).length()*.86||0);
  }
  const dir=mode==='layers'?new V(.4,.53,1):kind==='overview'||close?new V(.29,bottom?-.88:.88,.86):new V(0,bottom?-1:1,.0001);
  if(mode==='layers')camera.up.set(0,1,0);
  else camera.up.set(0,0,bottom?1:-1);
  if(mode==='layers'&&!close)extent=Math.max(extent,(cu.layers.length-1)*Number($('spacing').value)+span*.52);
  camera.position.copy(target).addScaledVector(dir.normalize(),extent*(close?1.96:mode==='layers'?2.50:2.12)/Math.min(1.20,camera.aspect/1.14));
  controls.target.copy(target);controls.update();draw();
}
function select(ref,focus=false,notify=true){
  const p=parts.get(ref);
  if(!p)return;
  selected=p;clear(marker);
  if(p.at)ring(marker,p,0x03ffec,3.4);
  for(const [key,b] of list)b.setAttribute('aria-pressed',key===ref);
  if(list.get(ref)?.hidden){$('query').value='';filter();}
  const item=list.get(ref);
  if(item)$('list').scrollTop=item.offsetTop-$('list').clientHeight/2;
  const status=assembled&&p.ref==='T1'?'设计绕组补模':native.has(ref)?'KiCad 模型':'仅标封装锚点';
  label('part',ref+' · '+p.value,(p.layer==='B.Cu'?'底面':'顶面')+'　设计位号 '+p.source+'　'+status);
  showValues();
  if(notify)post({type:'pick',ref});
  if(!$('loop').value){set('callout',ref+' · '+p.value);set('detail',p.at?'封装锚点　X '+p.at[0]+'　Y '+p.at[1]+' mm　·　'+status:status);}
  updateHeat();
  if(focus)view('zoom',p);
  draw();
}
function filter(){
  const q=$('query').value.toUpperCase();
  for(const [key,b] of list){
    const p=parts.get(key);
    b.hidden=![key,p.value,p.source].some(s=>s.toUpperCase().includes(q));
    b.classList.toggle('hidden',b.hidden);
  }
}
function updateLoop(){
  const row=data.paths[$('loop').value];clear(trace);
  $('route').textContent=(row?.ports||[]).map(pair=>pair.join(' → ')).join('\n');
  if(!row){
    set('metrics','显示已提取的铜路中心线。器件内部与跨回路互感不在路径中。');
    hint(flat()?'2D 布局':'板卡装配',flat()?'点选器件或走线　拖动平移　滚轮缩放':'拖动旋转　滚轮缩放　右键平移　点选器件');
    if(selected)select(selected.ref,false,false);
  }else{
    const v=row.nH.toFixed(2)+' nH　·　'+row.mOhm.toFixed(2)+' mΩ';
    label('metrics',v,row.edges.length?'高亮路径穿透显示，圆点对应换层位置。':'这份记录仅提供等效值。');
    plan?.resetNet();
    set('callout',row.name+'　'+v);set('detail','箭头为提取路径参考方向，圆点为换层。仅标示已提取的铜段。');
    const pts=x=>new V(x[0],(cu?.thickness_mm||1.6)+.05+x[2],x[1]);
    const segments=[];
    for(const [a,b] of row.edges){
      const start=pts(a),end=pts(b),length=start.distanceTo(end);
      if(length<1e-7)continue;
      const cylinder=new T.CylinderGeometry(a[2]===b[2]?.51:.86,a[2]===b[2]?.51:.86,length+.22,10,1,false);
      cylinder.applyQuaternion(new T.Quaternion().setFromUnitVectors(new V(0,1,0),end.clone().sub(start).normalize()));
      cylinder.translate(...start.lerp(end,.5).toArray());
      segments.push(...cylinder.toNonIndexed().getAttribute('position').array);cylinder.dispose();
    }
    const g=new T.BufferGeometry();
    g.setAttribute('position',new T.Float32BufferAttribute(segments,3));
    const m=new T.Mesh(g,new T.MeshBasicMaterial({color:0xff7210,depthTest:false,depthWrite:false,transparent:true}));
    m.renderOrder=6;trace.add(m);
  }
  appearance();draw();
}
function updateHeat(){
  clear(heat);
  const rows=data.thermal[$('case').value];
  if(!rows){set('temperature','选择工况查看归档温升。');draw();return;}
  for(const [ref,r] of Object.entries(rows)){
    const p=parts.get(ref);if(!p?.at||!(r.limit>0))continue;
    const k=Math.max(0,r.rise/r.limit),color=k<.72?new T.Color(0x2cded3).lerp(new T.Color(0xfec850),k/.72):new T.Color(0xfec850).lerp(new T.Color(0xff524f),Math.min(1,(k-.72)/.28));
    ring(heat,p,color,1.85,true);
  }
  const r=rows[selected?.ref];
  if(r)label('temperature',selected.ref+'　+'+r.rise.toFixed(1)+' K / '+r.limit+' K',r.temp.toFixed(1)+' °C　'+r.power.toFixed(3)+' W　'+r.basis);
  else set('temperature',selected?'本工况没有该位号的温升记录。':'点击着色点查看温升与限值。');
  draw();
}
function setup(model){
  board=model;
  model.scale.setScalar(1000);scene.add(model);
  // KiCad exports shiny metal with no environment. Keep the native geometry,
  // add a diffuse component so both faces remain readable offline.
  model.traverse(o=>{
    if(!o.isMesh)return;
    for(const mat of [o.material].flat()){
      mat.metalness=Math.min(.36,mat.metalness);
      mat.roughness=Math.max(.55,mat.roughness);
    }
  });
  const bounds=new T.Box3().setFromObject(model),size=bounds.getSize(new V());
  center=bounds.getCenter(new V());center.y=5;
  span=Math.max(size.x,size.z,1);
  for(const p of data.parts){
    let obj=model.getObjectByName(p.ref);
    if(!obj&&p.ref==='T1'&&data.transformer){
      try{obj=transformer(data.transformer,p);}catch(e){console.warn(e);cores.length=0;}
    }
    if(obj){
      native.set(p.ref,obj);
      obj.traverse(m=>{if(m.isMesh){pickables.push(m);m.userData.ref=p.ref;}});
    }else if(p.at)ring(marks,p,0xffc562,1.55);
    const b=document.createElement('button');
    for(const [tag,text] of [['b',p.ref],['span',p.value],['small',p.layer==='B.Cu'?'底面':obj?'顶面':'锚点']]){
      const e=document.createElement(tag);e.textContent=text;b.append(e);
    }
    b.onclick=()=>select(p.ref,true);b.title=p.source+' · '+p.value;list.set(p.ref,b);$('list').append(b);
  }
  marks.visible=false;
  model.traverse(o=>{
    if(!o.isMesh||o.userData.ref)return;
    const clone=m=>{const c=m.clone();c.userData.original={transparent:c.transparent,opacity:c.opacity,depth:c.depthWrite};substrate.add(c);return c;};
    o.material=Array.isArray(o.material)?o.material.map(clone):clone(o.material);
  });
  $('windings').hidden=!assembled;
  $('showCoils').onchange=()=>{for(const c of coils)c.visible=$('showCoils').checked;draw();};
  $('focusT').onclick=()=>select('T1',true);
  $('boardAlpha').oninput=appearance;
  set('count',native.size-Number(assembled)+' 个原生模型 / '+parts.size+' 个位号');
  $('opacityRow').classList.toggle('hidden',!assembled);
  $('opacity').oninput=()=>{for(const m of cores)m.material.opacity=1-Number($('opacity').value)/100;set('amount',$('opacity').value+'%');draw();};
  $('opacity').oninput();
  set('basis',(assembled?'T1 按当前设计的 '+data.transformer.summary.layer_count+' 层绕组补模，按封装锚点和板面估位。':'')+'缺少实体的器件可查看锚点。请在机械模型中复核装配间隙。');
  set('source','图板 SHA-256 · '+data.sha);
  $('query').oninput=filter;
  for(const id of ['overview','top','bottom','zoom'])$(id).onclick=()=>view(id,selected);
  $('bare').onclick=()=>{
    const hide=$('bare').getAttribute('aria-pressed')!=='true';
    $('bare').setAttribute('aria-pressed',hide);appearance();
  };
  $('mark').onclick=()=>{marks.visible=!marks.visible;$('mark').setAttribute('aria-pressed',marks.visible);draw();};
  $('loop').add(new Option('整板 · 不高亮',''));
  for(const [key,row] of Object.entries(data.paths))$('loop').add(new Option(row.name+'　'+row.nH.toFixed(2)+' nH',key));
  $('copper').hidden=!Object.keys(data.paths).length&&!data.caps.length;
  set('caps',data.caps.map(c=>c.name+' '+c.pF.toFixed(2)+' pF').join('　'));
  $('loop').onchange=()=>{updateLoop();if(mode==='loops')plan.focusLoop();};updateLoop();
  $('case').add(new Option('关闭温升标记',''));
  for(const key of Object.keys(data.thermal))$('case').add(new Option(key,key));
  $('heat').hidden=!Object.keys(data.thermal).length;
  $('case').onchange=updateHeat;
  let start;
  const canvas=renderer?.domElement;
  if(canvas){
  canvas.addEventListener('pointerdown',e=>{start=[e.clientX,e.clientY];});
  canvas.addEventListener('pointerup',e=>{
    if(!start||e.button!==0||Math.hypot(e.clientX-start[0],e.clientY-start[1])>5)return;
    const r=canvas.getBoundingClientRect(),ray=new T.Raycaster();
    ray.setFromCamera(new T.Vector2(2*(e.clientX-r.left)/r.width-1,1-2*(e.clientY-r.top)/r.height),camera);
    if(mode==='layers'){
      const hit=ray.intersectObjects(expansion.children,false)[0];
      if(hit?.uv){
        const [x,y,u,v]=cu.bounds,px=x+hit.uv.x*(u-x),py=y+(1-hit.uv.y)*(v-y);
        const pad=cu.ports.find(p=>p.layers[hit.object.name]&&Math.hypot(p.at[0]-px,p.at[1]-py)<Math.max(1,...p.size)/1.5);
        if(pad)select(pad.owner);
        hint(hit.object.name,(pad?pad.ref+' · '+pad.net+'　':'')+'X '+px.toFixed(2)+'　Y '+py.toFixed(2)+' mm');
      }
      return;
    }
    const surface=ray.intersectObject(model,true).find(h=>h.object.visible&&(!h.object.userData.ref||native.get(h.object.userData.ref)?.visible));
    const body=ray.intersectObjects(pickables.filter(m=>m.visible&&native.get(m.userData.ref).visible),false)[0];
    const hit=ray.intersectObjects([...heat.children,...(marks.visible?marks.children:[])],false)[0]||
        (body&&(!surface||body.distance<=surface.distance+.02)?body:null);
    if(hit)select(hit.object.userData.ref);
  });
  }
  configure();
  const focus=data.parts.find(p=>p.ref===data.focus||p.source===data.focus);
  const first=focus||parts.get('Q1')||data.parts[0];
  if(first)select(first.ref,false,false);
  $('wait').hidden=true;draw();post({type:'ready',mode,ref:first?.ref||'',layers:cu?.layers.length||0,parts:parts.size,assembled});
}
function showValues(){
  const box=$('values');box.replaceChildren();
  if(!selected)return;
  const rows=data.values?.rows?.[selected.source];
  const shared=data.parts.filter(p=>p.source===selected.source);
  const title=document.createElement('div');
  if(rows?.length){
    title.textContent='设计计算　'+data.values.vin+(shared.length>1?' · '+selected.source+' 合计口径':'');
    box.append(title);
    for(const [name,value,info] of rows){
      const row=document.createElement('div'),text=document.createElement('strong');
      text.textContent=value;row.append(name,text);row.title=info;box.append(row);
    }
  }
  if(shared.length>1){
    const more=document.createElement('small');
    more.textContent=shared.map(p=>p.ref).join(' / ')+' 共用设计位号，点选可分别定位。';box.append(more);
  }
}
function appearance(){
  if(!board)return;
  const layered=mode==='layers';
  expansion.visible=layered;board.visible=!layered;
  marker.visible=heat.visible=trace.visible=!layered;
  marks.visible=!layered&&$('mark').getAttribute('aria-pressed')==='true';
  for(const obj of native.values())obj.visible=!layered&&$('bare').getAttribute('aria-pressed')!=='true';
  const percent=Number($('boardAlpha').value);
  set('alphaText',percent+'%');
  for(const mat of substrate){
    const m=mat.userData.original,alpha=Math.min(1-percent/100,path()?.edges?.length ? .35 : 1);
    mat.opacity=m.opacity*alpha;
    mat.transparent=m.transparent||alpha<1;
    mat.depthWrite=m.depth&&alpha===1;
    mat.needsUpdate=true;
  }
  draw();
}
function explode(){
  if(!plan||mode!=='layers'||layerFrame)return;
  layerFrame=requestAnimationFrame(()=>{
    layerFrame=0;
    for(const mesh of expansion.children)mesh.material.map?.dispose();
    clear(expansion);
    if(mode!=='layers')return;
    const [x,y,u,v]=cu.bounds,d=Number($('spacing').value);
    for(const l of plan.layers){
      if(!l.visible||!l.alpha)continue;
      const texture=new T.CanvasTexture(plan.texture(l));texture.colorSpace=T.SRGBColorSpace;
      texture.anisotropy=Math.min(4,renderer.capabilities.getMaxAnisotropy());
      const m=new T.Mesh(new T.PlaneGeometry(u-x,v-y),new T.MeshBasicMaterial({
        map:texture,side:T.DoubleSide,transparent:true,depthWrite:false,opacity:l.alpha/100,alphaTest:.01}));
      m.name=l.name;m.rotation.x=-Math.PI/2;m.position.set((x+u)/2,((cu.layers.length-1)/2-l.i)*d,(y+v)/2);
      expansion.add(m);
    }
    draw();
  });
}
function switchTo(next){
  if(!available(next))return;
  const prev=mode;
  if(configured&&prev===next)return;
  if(configured&&!flat()&&camera)poses.set(mode,[camera.position.clone(),camera.up.clone(),controls.target.clone()]);
  mode=next;document.body.dataset.mode=mode;
  for(const b of document.querySelectorAll('[data-mode]'))b.setAttribute('aria-pressed',mode===b.dataset.mode);
  const layered=mode==='layers';
  for(const id of ['display','bare','mark'])$(id).hidden=mode!=='3d';
  for(const id of ['measure','unpick','scale'])$(id).hidden=!flat();
  $('spacingRow').hidden=!layered;
  $('layers').hidden=mode==='3d';
  $('heat').hidden=layered||!Object.keys(data.thermal).length;
  $('copper').hidden=layered||(!Object.keys(data.paths).length&&!data.caps.length);
  $('top').hidden=$('bottom').hidden=layered;
  if(renderer)renderer.domElement.hidden=flat();
  plan?.show(flat());
  if(next==='loops'&&!path())$('loop').value=Object.keys(data.paths)[0]||'';
  if(prev==='loops'&&next==='2d')$('loop').value='';
  if(next==='loops'&&prev!=='loops')plan.focusLoop();
  if(next==='2d'&&prev==='loops')plan.zoomTo();
  if(layered){
    explode();hint('铜层分解　·　'+cu.layers.length+' 层','由顶层向下排列，展开间距仅用于观察。点击铜层可读坐标。');
  }else updateLoop();
  if(!flat()){
    const pose=poses.get(next);
    if(pose){
      camera.position.copy(pose[0]);camera.up.copy(pose[1]);controls.target.copy(pose[2]);controls.update();
    }else view('overview');
  }
  configured=true;
  appearance();
  $('layers').parentElement.scrollTop=0;
}
function available(m){
  if(m==='3d')return !!renderer;
  if(!cu)return false;
  if(m==='layers')return !!renderer;
  if(m==='loops')return Object.keys(data.paths).length>0;
  return true;
}
function configure(){
  if(cu){
    plan=layout(cu,host,{selected:()=>selected,pick:ref=>select(ref),path,clearLoop:()=>{$('loop').value='';updateLoop();},
      hint,restore:updateLoop,layersChanged:explode});
    set('boardInfo',cu.layers.length+' 铜层　·　'+cu.ports.length+' 焊盘　·　'+cu.vias.length+' 过孔　·　'+cu.tracks.length+' 段走线');
    $('spacing').oninput=()=>{
      for(const m of expansion.children)m.position.y=((cu.layers.length-1)/2-cu.layers.indexOf(m.name))*Number($('spacing').value);
      draw();
    };
  }
  if(data.notes?.length){$('notes').hidden=false;set('notes',data.notes.join(' '));}
  for(const b of document.querySelectorAll('[data-mode]')){
    b.disabled=!available(b.dataset.mode);
    b.title=b.disabled?(b.dataset.mode==='loops'?'尚无同版回路提取记录':'该视图缺少可用的几何或图形支持'):'';
    b.onclick=()=>switchTo(b.dataset.mode);
  }
  $('wide').onclick=()=>{
    const wide=document.body.classList.toggle('wide');set('wide',wide?'展开侧栏':'收起侧栏');
    $('wide').setAttribute('aria-pressed',wide);
  };
  window.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&document.body.classList.contains('wide'))$('wide').click();
    if(bridge&&e.ctrlKey&&e.key.toLowerCase()==='k'){e.preventDefault();post({type:'jump'});}
  });
  $('jump').hidden=!bridge;
  for(const b of document.querySelectorAll('[data-go]'))b.onclick=()=>{if(selected)post({type:'go',target:b.dataset.go,ref:selected.ref});};
  bridge?.addEventListener('message',event=>{
    const msg=event.data;
    if(msg.type==='focus'){
      const p=msg.boardRef?parts.get(msg.ref):data.parts.find(p=>p.source===msg.ref);
      if(p)select(p.ref,msg.zoom!==false,false);
      else hint('未匹配到 '+msg.ref,'可在器件定位中按板端位号或型号搜索。');
    }else if(msg.type==='mode')switchTo(msg.mode);
    else if(msg.type==='hint')hint(msg.title,msg.detail);
    else if(msg.type==='values'){data.values=msg.values;showValues();}
    else if(msg.type==='wide')$('wide').click();
  });
  switchTo(renderer?'3d':'2d');
}
function fallback(e){
  if(!cu){error(e);return;}
  if(renderer){renderer.domElement.remove();renderer.dispose();renderer=null;}
  if(e)data.notes.push('3D 未能加载，已切换 2D。'+e.message);
  try{setup(new T.Group());}catch(ex){error(ex);}
}
try{
  set('title',data.revision+'　'+data.name);set('sha','SHA-256 · '+data.sha.slice(0,12));
  if(!$('glb').textContent)throw Error('没有可用装配模型。');
  renderer=new T.WebGLRenderer({antialias:true,alpha:true});renderer.setPixelRatio(Math.min(2,devicePixelRatio));
  host.prepend(renderer.domElement);
  camera=new T.PerspectiveCamera(32,1,.12,20000);camera.position.set(50,150,180);
  controls=new OrbitControls(camera,renderer.domElement);controls.minDistance=4;controls.maxDistance=5000;
  controls.addEventListener('change',draw);
  scene.add(new T.HemisphereLight(0xffffff,0xabbfd7,2.1));
  for(const [x,y,z,i] of [[60,140,90,2],[-80,-110,-60,1.65]]){
    const l=new T.DirectionalLight(0xfff9eb,i);l.position.set(x,y,z);scene.add(l);
  }
  function resize(){if(!renderer||!host.clientWidth||!host.clientHeight)return;camera.aspect=host.clientWidth/host.clientHeight;camera.updateProjectionMatrix();renderer.setSize(host.clientWidth,host.clientHeight,false);draw();}
  new ResizeObserver(resize).observe(host);resize();
  const raw=Uint8Array.from(atob($('glb').textContent),c=>c.charCodeAt(0));
  new GLTFLoader().parse(raw.buffer,'',gltf=>{try{setup(gltf.scene);}catch(e){error(e);}},fallback);
}catch(e){fallback(e);}

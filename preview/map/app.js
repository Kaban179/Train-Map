const status = document.getElementById('status');
const themeButton = document.getElementById('theme');
let dark = false;
const styles = {light:'/styles/bright.json',dark:'/styles/dark.json'};
const railLayers = {
  light:['tunnel-railway','railway-transit','railway-service','railway','bridge-railway'],
  dark:['railway_transit','railway_minor','railway']
};
const query = new URLSearchParams(location.search);
const lon = Number(query.get('lon')), lat = Number(query.get('lat')), zoom = Number(query.get('zoom'));
const scene = query.has('lon') && query.has('lat') && query.has('zoom') && lon>=36 && lon<=38 && lat>=55 && lat<=57 && zoom>=8 && zoom<=18;
const map = new maplibregl.Map({container:'map',style:styles.light,center:scene?[lon,lat]:[36.9,56.05],zoom:scene?zoom:8.5,canvasContextAttributes:{preserveDrawingBuffer:query.get('qa')==='1'}});
map.addControl(new maplibregl.NavigationControl({showCompass:false}),'top-right');
let routeBounds=null;
let routeData=null;
function fit(duration=600){const r=document.querySelector('header').getBoundingClientRect();const mobile=window.innerWidth<=600;const padding=mobile?{top:Math.ceil(r.bottom+20),left:30,right:30,bottom:30}:{top:40,left:Math.ceil(r.right+20),right:40,bottom:40};map.fitBounds(routeBounds||[[36.68,55.76],[37.67,56.34]],{padding,duration});}
document.getElementById('fit').onclick=()=>fit();
themeButton.onclick=()=>{dark=!dark;document.body.classList.toggle('dark',dark);themeButton.textContent=dark?'Светлая тема':'Тёмная тема';status.textContent='Загрузка карты и геометрии…';map.setStyle(dark?styles.dark:styles.light,{diff:false});};
let styleRevision=0;
let fitted=false;
map.on('style.load',async()=>{
  const revision=++styleRevision;
  const selected=dark?'dark':'light';
  const layers=map.getStyle().layers;
  const missing=[];
  for(const id of railLayers[selected]){
    const layer=layers.find(l=>l.id===id && l.type==='line' && l.source==='openmaptiles' && l['source-layer']==='transportation');
    if(!layer){missing.push(id);continue;}
    if(dark) map.setLayerZoomRange(id,6,24);
    map.setPaintProperty(id,'line-color',dark?'#e6b85b':'#6b7280');
    map.setPaintProperty(id,'line-width',['interpolate',['linear'],['zoom'],10,1.5,13,2.5,16,4,20,8]);
  }
  try {
    const responses=await Promise.all(['/geometry/corridor.geojson','/geometry/stations.geojson'].map(u=>fetch(u)));
    if(responses.some(r=>!r.ok)) throw new Error('geometry unavailable');
    const [route,stations]=await Promise.all(responses.map(r=>r.json()));
    if(revision!==styleRevision || selected!==(dark?'dark':'light')) return;
    routeData=route;
    map.addSource('corridor',{type:'geojson',data:route,tolerance:0});
    map.addLayer({id:'corridor',type:'line',source:'corridor',layout:{'line-cap':'round','line-join':'round'},paint:{'line-color':dark?'#ffe08a':'#4b5563','line-width':['interpolate',['linear'],['zoom'],8,2,16,4]}});
    map.addSource('stations',{type:'geojson',data:stations});
    map.addLayer({id:'stations',type:'circle',source:'stations',paint:{'circle-radius':['interpolate',['linear'],['zoom'],8,3,13,4,16,5],'circle-color':'#d34b3f','circle-stroke-color':dark?'#1a252a':'#4d4240','circle-stroke-width':1.2}});
    map.addLayer({id:'station-labels',type:'symbol',source:'stations',minzoom:10,layout:{'text-field':['coalesce',['get','name'],''],'text-font':['Noto Sans Regular'],'text-size':['interpolate',['linear'],['zoom'],10,10,16,13],'text-offset':[0,1.1],'text-anchor':'top','text-optional':true},paint:{'text-color':dark?'#e5e5df':'#263943','text-halo-color':dark?'#17242b':'#f4f3e9','text-halo-width':1.2}});
    if (route.geometry && route.geometry.type==='LineString') {
      const bounds=route.geometry.coordinates.reduce((b,c)=>b.extend(c),new maplibregl.LngLatBounds());
      if (!bounds.isEmpty()) {routeBounds=bounds; if(!scene && !fitted) {fit(0); fitted=true;}}
    }
    status.textContent=missing.length?'Не найдены слои подложки: '+missing.join(', '):'Маршрут OSM · визуальная проверка';
  } catch(error) { status.textContent='Геометрия загружается или недоступна. Проверьте файлы маршрута и станций.'; }
});
map.on('click','stations',e=>{const p=e.features[0].properties;const box=document.createElement('div');const title=document.createElement('strong');title.textContent=p.name||'Станция';box.append(title,document.createElement('br'),document.createTextNode('Геометрия пути: участники OpenStreetMap · ODbL'));if(p.coordinate_source) box.append(document.createElement('br'),document.createTextNode('Источник координат станции: '+p.coordinate_source));new maplibregl.Popup().setLngLat(e.features[0].geometry.coordinates).setDOMContent(box).addTo(map);});
map.on('error',()=>{status.textContent='Ошибка загрузки карты. Проверьте сеть и файлы.';});
// Developer-only comparison of the selected OSM route to visible vector-tile rails.
if (query.get('qa')==='1') {
  const output=document.createElement('output');
  output.id='qa-result'; output.hidden=true; document.body.append(output);
  let pending=false;
  function measure() {
    if(pending || window.__qaTourRunning) return;
    pending=true;
    requestAnimationFrame(async()=>{
      pending=false;
      const result={status:'NOT_CHECKED',zoom:map.getZoom(),samples:0,railFeatures:0};
      try {
        if(!map.areTilesLoaded() || !map.getSource('openmaptiles') || !map.getSource('corridor')) throw Error('tiles or route unavailable');
        const route=routeData;
        if(!route) throw Error('route unavailable');
        if(route.geometry?.type!=='LineString') throw Error('unsupported route');
        const canvas=map.getCanvas(), w=canvas.clientWidth, h=canvas.clientHeight;
        const rails=map.querySourceFeatures('openmaptiles',{sourceLayer:'transportation'}).filter(f=>['rail','transit'].includes(f.properties?.class));
        result.railFeatures=rails.length;
        const segments=[];
        function addLine(line){for(let i=1;i<line.length;i++){const a=map.project(line[i-1]),b=map.project(line[i]);if(Math.max(a.x,b.x)>=-20&&Math.min(a.x,b.x)<=w+20&&Math.max(a.y,b.y)>=-20&&Math.min(a.y,b.y)<=h+20)segments.push([a,b]);}}
        for(const f of rails){if(f.geometry.type==='LineString')addLine(f.geometry.coordinates);else if(f.geometry.type==='MultiLineString')f.geometry.coordinates.forEach(addLine);}
        if(!segments.length) throw Error('no visible rail geometry');
        const samples=[];
        const coords=route.geometry.coordinates;
        for(let i=1;i<coords.length;i++){
          const a=map.project(coords[i-1]),b=map.project(coords[i]);
          if(Math.max(a.x,b.x)<0||Math.min(a.x,b.x)>w||Math.max(a.y,b.y)<0||Math.min(a.y,b.y)>h)continue;
          const n=Math.max(1,Math.ceil(Math.hypot(b.x-a.x,b.y-a.y)/8));
          for(let j=0;j<n;j++){
            const t=j/n,x=a.x+(b.x-a.x)*t,y=a.y+(b.y-a.y)*t;
            if(x<0||x>w||y<0||y>h)continue;
            let best=Infinity;
            for(const [c,d] of segments){const dx=d.x-c.x,dy=d.y-c.y,len=dx*dx+dy*dy;const u=len?Math.max(0,Math.min(1,((x-c.x)*dx+(y-c.y)*dy)/len)):0;best=Math.min(best,Math.hypot(x-c.x-u*dx,y-c.y-u*dy));}
            samples.push(best);
          }
        }
        if(samples.length<10) throw Error('fewer than 10 route samples in viewport');
        samples.sort((a,b)=>a-b);result.samples=samples.length;result.p95px=samples[Math.ceil(samples.length*.95)-1];result.maxpx=samples.at(-1);result.status='MEASURED';
      } catch(error) {result.reason=String(error.message||error);}
      output.textContent=JSON.stringify(result); output.dataset.qaResult=output.textContent;
    });
  }
  map.on('idle',measure);
}

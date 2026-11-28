/* QA-only route traversal. Measurements are to nearest visible rail, not track identity. */
if (query.get('qa') === '1') {
  const panel=document.createElement('section');
  panel.id='qa-tour';
  panel.innerHTML='<strong>QA маршрута</strong> <button id="qa-start">Пройти весь маршрут</button> <span id="qa-progress"></span><div><button id="qa-prev">←</button> <span id="qa-page"></span> <button id="qa-next">→</button> <a id="qa-download" hidden>JSON</a> <a id="qa-gallery-download" hidden>Галерея HTML</a></div><div id="qa-gallery"></div><output id="qa-tour-result" hidden></output>';
  document.body.append(panel);
  const start=panel.querySelector('#qa-start'), progress=panel.querySelector('#qa-progress');
  const output=panel.querySelector('#qa-tour-result'), gallery=panel.querySelector('#qa-gallery');
  const prev=panel.querySelector('#qa-prev'), next=panel.querySelector('#qa-next'), pageLabel=panel.querySelector('#qa-page'), download=panel.querySelector('#qa-download'), galleryDownload=panel.querySelector('#qa-gallery-download');
  let frames=[],page=0;
  function renderPage(){
    const pages=Math.max(1,Math.ceil(frames.length/12)); page=Math.min(Math.max(0,page),pages-1);
    pageLabel.textContent=`${page+1} / ${pages}`; prev.disabled=page===0; next.disabled=page===pages-1;
    gallery.replaceChildren(...frames.slice(page*12,page*12+12));
  }
  prev.onclick=()=>{page--;renderPage();}; next.onclick=()=>{page++;renderPage();}; renderPage();
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function ready(){
    const end=Date.now()+25000;
    while(Date.now()<end){if(map.getSource('corridor')&&map.getSource('openmaptiles')&&map.areTilesLoaded()&&!map.isMoving())return;await delay(150);}
    throw Error('tiles or route unavailable within 25 seconds');
  }
  async function idleAfterMove(center,zoom){
    const idle=new Promise((resolve,reject)=>{const timer=setTimeout(()=>{map.off('idle',onIdle);reject(Error('idle timeout'));},25000);function onIdle(){clearTimeout(timer);resolve();}map.once('idle',onIdle);});
    map.jumpTo({center,zoom,bearing:0,pitch:0});
    map.triggerRepaint();
    await idle; await ready();
  }
  function distance(a,b){const rad=Math.PI/180,dlat=(b[1]-a[1])*rad,dlon=(b[0]-a[0])*rad;const q=Math.sin(dlat/2)**2+Math.cos(a[1]*rad)*Math.cos(b[1]*rad)*Math.sin(dlon/2)**2;return 12742000*Math.asin(Math.min(1,Math.sqrt(q)));}
  function sampleRoute(coords){
    const samples=[{coord:coords[0],chainage:0}], cumulative=0;
    let metres=cumulative;
    for(let i=1;i<coords.length;i++){
      const a=coords[i-1],b=coords[i],p=map.project(a),q=map.project(b),n=Math.max(1,Math.ceil(Math.hypot(q.x-p.x,q.y-p.y)/8)),length=distance(a,b);
      for(let j=1;j<=n;j++){const t=j/n;samples.push({coord:[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t],chainage:metres+length*t});}
      metres+=length;
    }
    return samples;
  }
  function groups(samples){
    const limit=Math.min(map.getCanvas().clientWidth,map.getCanvas().clientHeight)*0.80;
    const ranges=[];let first=0;
    while(first<samples.length-1){let last=first, pixels=0;
      while(last<samples.length-1){const a=map.project(samples[last].coord),b=map.project(samples[last+1].coord),d=Math.hypot(b.x-a.x,b.y-a.y);if(last>first&&pixels+d>limit)break;pixels+=d;last++;}
      ranges.push([first,last]);first=last;
    }
    return ranges;
  }
  function measureGroup(samples,first,last){
    const w=map.getCanvas().clientWidth,h=map.getCanvas().clientHeight;
    const features=map.querySourceFeatures('openmaptiles',{sourceLayer:'transportation'}).filter(f=>['rail','transit'].includes(f.properties?.class));
    const lines=[];
    function add(coords){for(let i=1;i<coords.length;i++){const a=map.project(coords[i-1]),b=map.project(coords[i]);if(Math.max(a.x,b.x)>=-20&&Math.min(a.x,b.x)<=w+20&&Math.max(a.y,b.y)>=-20&&Math.min(a.y,b.y)<=h+20)lines.push([a,b]);}}
    for(const f of features){if(f.geometry.type==='LineString')add(f.geometry.coordinates);else if(f.geometry.type==='MultiLineString')f.geometry.coordinates.forEach(add);}
    if(!lines.length)throw Error('no visible rail geometry');
    return samples.slice(first,last+1).map(sample=>{
      const p=map.project(sample.coord);if(p.x<0||p.x>w||p.y<0||p.y>h)throw Error('assigned route sample outside viewport');
      let best=Infinity;
      for(const [a,b] of lines){const dx=b.x-a.x,dy=b.y-a.y,len=dx*dx+dy*dy,t=len?Math.max(0,Math.min(1,((p.x-a.x)*dx+(p.y-a.y)*dy)/len)):0;best=Math.min(best,Math.hypot(p.x-a.x-t*dx,p.y-a.y-t*dy));}
      return {chainage_m:sample.chainage,px:best};
    });
  }
  function frame(record){
    const item=document.createElement('figure'), caption=document.createElement('figcaption');
    caption.textContent=`${record.theme} z${record.zoom} · ${(record.from_m/1000).toFixed(2)}–${(record.to_m/1000).toFixed(2)} км · ${record.status==='MEASURED'?`max ${record.max_px.toFixed(2)} px`:record.status}`;
    try{const c=document.createElement('canvas');c.width=360;c.height=Math.round(360*map.getCanvas().height/map.getCanvas().width);c.getContext('2d').drawImage(map.getCanvas(),0,0,c.width,c.height);const img=document.createElement('img');img.src=c.toDataURL('image/jpeg',.75);img.alt=caption.textContent;item.append(img);}catch(e){caption.textContent+=' · снимок недоступен';record.capture_error=String(e);}
    item.append(caption);frames.push(item);
  }
  start.onclick=async()=>{
    window.__qaTourRunning=true;start.disabled=true;themeButton.disabled=true;document.getElementById('fit').disabled=true;frames=[];page=0;renderPage();download.hidden=true;galleryDownload.hidden=true;
    const report={version:1,started_at:new Date().toISOString(),method:'Every input line segment subdivided to at most 8 screen pixels; nearest loaded vector-tile rail/transit, CSS pixels. This does not identify the correct parallel track.',viewport:{width:map.getCanvas().clientWidth,height:map.getCanvas().clientHeight},scenes:[],status:'NOT_CHECKED'};
    try{
      await ready();if(routeData?.geometry?.type!=='LineString'||routeData.geometry.coordinates.length<2)throw Error('route must be a nonempty LineString');
      const coords=routeData.geometry.coordinates;
      const response=await fetch('/geometry/corridor.geojson',{cache:'no-store'});if(!response.ok)throw Error('route hash unavailable');
      const encoded=await response.arrayBuffer();
      report.route_file_sha256=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',encoded)),b=>b.toString(16).padStart(2,'0')).join('');
      const coordinateBytes=new TextEncoder().encode(JSON.stringify(coords));
      report.coordinates_sha256=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',coordinateBytes)),b=>b.toString(16).padStart(2,'0')).join('');
      for(const theme of ['light','dark']){
        if(dark!==(theme==='dark')){const previous=styleRevision;themeButton.disabled=false;themeButton.click();themeButton.disabled=true;const until=Date.now()+25000;while(styleRevision===previous&&Date.now()<until)await delay(100);if(styleRevision===previous)throw Error('style load timeout');await ready();}
        for(const z of [10,13,16]){
          await idleAfterMove(coords[0],z);
          const samples=sampleRoute(coords), ranges=groups(samples);
          for(let index=0;index<ranges.length;index++){
            const [first,last]=ranges[index],middle=(samples[first].chainage+samples[last].chainage)/2;
            let mid=first;while(mid<last && samples[mid+1].chainage<middle)mid++;
            const a=samples[mid],b=samples[Math.min(mid+1,last)],span=b.chainage-a.chainage,t=span?(middle-a.chainage)/span:0;
            const sceneCenter=[a.coord[0]+(b.coord[0]-a.coord[0])*t,a.coord[1]+(b.coord[1]-a.coord[1])*t];
            const record={theme,zoom:z,scene:index+1,total:ranges.length,from_m:samples[first].chainage,to_m:samples[last].chainage,first_sample:first,last_sample:last,status:'NOT_CHECKED'};
            progress.textContent=`${theme} z${z}: ${index+1}/${ranges.length}`;
            const sceneErrors=[];const onError=e=>sceneErrors.push(String(e.error?.message||'map error'));map.on('error',onError);
            try{await idleAfterMove(sceneCenter,z);if(sceneErrors.length)throw Error('map errors: '+sceneErrors.join('; '));const values=measureGroup(samples,first,last);const ordered=values.map(v=>v.px).sort((a,b)=>a-b);record.samples=values;record.max_px=ordered[ordered.length-1];record.p95_px=ordered[Math.ceil(ordered.length*.95)-1];record.status='MEASURED';}
            catch(e){record.reason=String(e.message||e);}finally{map.off('error',onError);}
            frame(record);report.scenes.push(record);if(index%12===0)renderPage();
          }
          report[`${theme}_${z}`]={sample_count:samples.length,segment_count:coords.length-1,range_count:ranges.length,total_m:samples.at(-1).chainage};
        }
      }
      report.status=report.scenes.length && report.scenes.every(s=>s.status==='MEASURED'&&!s.capture_error)?(report.scenes.every(s=>s.max_px<=2)?'MEASURED_WITHIN_2PX':'EXCEEDS_2PX'):'NOT_CHECKED';
    }catch(e){report.error=String(e.message||e);}
    report.finished_at=new Date().toISOString();output.textContent=JSON.stringify(report);output.dataset.qaResult=output.textContent;
    const blob=new Blob([output.textContent],{type:'application/json'});download.href=URL.createObjectURL(blob);download.download='route-qa.json';download.hidden=false;
    const galleryHtml='<!doctype html><html lang="ru"><meta charset="utf-8"><title>QA галерея маршрута</title><style>body{font:12px sans-serif}.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:5px}figure{margin:0}img{width:100%}figcaption{overflow-wrap:anywhere}@media print{.grid{break-after:page;grid-template-rows:repeat(3,1fr)}}</style><p>© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>, ODbL · <a href="https://openmaptiles.org/">OpenMapTiles</a> · <a href="https://openfreemap.org/">OpenFreeMap</a></p>'+Array.from({length:Math.ceil(frames.length/12)},(_,i)=>'<section class="grid">'+frames.slice(i*12,i*12+12).map(f=>f.outerHTML).join('')+'</section>').join('')+'</html>';
    galleryDownload.href=URL.createObjectURL(new Blob([galleryHtml],{type:'text/html'}));galleryDownload.download='route-qa-gallery.html';galleryDownload.hidden=false;
    progress.textContent=`${report.status} · ${report.scenes.length} сцен`;renderPage();window.__qaTourRunning=false;start.disabled=false;themeButton.disabled=false;document.getElementById('fit').disabled=false;
  };
}

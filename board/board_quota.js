(function initQuotaBar(){
  const bar=$('quota-bar');
  if(!bar)return;
  const ICONS={
    claude:'<svg class="q-ico" viewBox="0 0 14 14" width="14" height="14" aria-hidden="true"><path fill="#f09572" d="M7 .8l1.2 4.1 3.7-2.2-2.2 3.7L13.2 7l-3.5 1.2 2.2 3.7-3.7-2.2L7 13.2 5.8 9.7l-3.7 2.2 2.2-3.7L.8 7l3.5-1.2-2.2-3.7 3.7 2.2z"/></svg>',
    agy:'<svg class="q-ico" viewBox="0 0 14 14" width="14" height="14" aria-hidden="true"><path fill="#8ddcff" d="M7 .6c.4 3.4 2.9 5.9 6.4 6.4-3.5.5-6 3-6.4 6.4-.4-3.4-2.9-5.9-6.4-6.4C4.1 6.5 6.6 4 7 .6z"/></svg>',
    codex:'<svg class="q-ico" viewBox="0 0 14 14" width="14" height="14" aria-hidden="true"><path fill="none" stroke="#72e2bf" stroke-width="1.4" stroke-linejoin="round" d="M7 1.2l5 2.9v5.8l-5 2.9-5-2.9V4.1z"/><circle cx="7" cy="7" r="1.9" fill="#72e2bf"/></svg>',
  };
  const DEFAULTS=[
    {id:'claude',label:'Claude'},
    {id:'agy',label:'Gemini (AGY)'},
    {id:'codex',label:'Codex'},
  ];
  const nodes=new Map();
  let qTimer=0;

  const fmtPct=v=>{
    if(typeof v!=='number'||!Number.isFinite(v))return'–';
    return(Math.abs(v-Math.round(v))<0.05?String(Math.round(v)):v.toFixed(1))+'%';
  };
  const fmtTokLocal=v=>{
    if(typeof v!=='number'||!Number.isFinite(v))return'';
    if(v>=1e6)return(v/1e6).toFixed(1)+'M';
    if(v>=1e4)return(Math.round(v/1e3)/10)+'만';
    return Math.round(v).toLocaleString('ko-KR');
  };
  const fmtClock=iso=>{
    const ms=typeof iso==='string'?Date.parse(iso):NaN;
    if(Number.isNaN(ms))return'';
    return new Date(ms).toLocaleTimeString('ko-KR',{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  };
  const fmtReset=iso=>{
    const ms=typeof iso==='string'?Date.parse(iso):NaN;
    if(Number.isNaN(ms))return'';
    const d=new Date(ms), now=new Date();
    const sameDay=d.getFullYear()===now.getFullYear()&&d.getMonth()===now.getMonth()&&d.getDate()===now.getDate();
    const local=sameDay
      ?d.toLocaleTimeString('ko-KR',{hour:'2-digit',minute:'2-digit',hour12:false})
      :d.toLocaleString('ko-KR',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});
    const diff=Math.floor((ms-Date.now())/1000);
    if(diff<=0)return'초기화 경과 ('+local+')';
    if(diff<3600)return Math.max(1,Math.ceil(diff/60))+'분 후 ('+local+')';
    if(diff<86400)return Math.floor(diff/3600)+'시간 '+Math.floor((diff%3600)/60)+'분 후 ('+local+')';
    return Math.floor(diff/86400)+'일 '+Math.floor((diff%86400)/3600)+'시간 후 ('+local+')';
  };
  const chipOf=src=>src==='live'?['실시간 한도','live']:src==='local_logs'?['로컬 기록','local']:['미연결','off'];

  function clampTip(item){
    const tip=item.querySelector('.q-tip');
    if(!tip)return;
    tip.style.right='0px';
    tip.style.left='auto';
    const r=tip.getBoundingClientRect();
    const vw=document.documentElement.clientWidth||innerWidth;
    if(r.width===0)return;
    if(r.left<8){
      const shift=Math.min(8-r.left,vw-8-r.right);
      tip.style.right=(-Math.round(shift))+'px';
    }else if(r.right>vw-8){
      tip.style.right=Math.round(r.right-(vw-8))+'px';
    }
  }

  function ensureItem(id,label){
    let el=nodes.get(id);
    if(el)return el;
    el=document.createElement('div');
    el.className='q-item';
    el.tabIndex=0;
    el.dataset.provider=id;
    el.setAttribute('aria-label',label+' 한도 불러오는 중');
    el.innerHTML=(ICONS[id]||'')
      +'<div class="q-bar"><div class="q-fill"></div><div class="q-fill-wk" hidden></div><span class="q-num">–</span></div>'
      +'<div class="q-tip" role="tooltip"></div>';
    el.addEventListener('mouseenter',()=>clampTip(el));
    el.addEventListener('focusin',()=>clampTip(el));
    bar.appendChild(el);
    nodes.set(id,el);
    return el;
  }

  function winRow(winLabel,used,rem,resetsAt,dotColor){
    const resetTxt=fmtReset(resetsAt);
    const dot=dotColor?'<i class="q-dot" style="background:'+dotColor+'" aria-hidden="true"></i>':'';
    return '<div class="q-row"><div class="q-row-top"><em>'+dot+E(winLabel||'한도')+'</em><strong>남음 '+E(fmtPct(rem))+' · 사용 '+E(fmtPct(used))+'</strong></div>'
      +(resetTxt?'<div class="q-sub">초기화 '+E(resetTxt)+'</div>':'')+'</div>';
  }

  function renderProvider(p){
    const el=ensureItem(p.id,p.label||p.id);
    const qbar=el.querySelector('.q-bar');
    const fill=el.querySelector('.q-fill');
    const wk=el.querySelector('.q-fill-wk');
    const num=el.querySelector('.q-num');
    const tip=el.querySelector('.q-tip');
    const isExp=Boolean(p.expired);
    const rawRem=(typeof p.remaining_pct==='number'&&Number.isFinite(p.remaining_pct))
      ?p.remaining_pct
      :((typeof p.used_pct==='number'&&Number.isFinite(p.used_pct))?100-p.used_pct:NaN);
    const hasPct=p.available&&Number.isFinite(rawRem);
    const remClamped=hasPct?Math.max(0,Math.min(100,rawRem)):0;
    const secRaw=(p.secondary&&typeof p.secondary.remaining_pct==='number'&&Number.isFinite(p.secondary.remaining_pct))
      ?p.secondary.remaining_pct
      :((p.secondary&&typeof p.secondary.used_pct==='number'&&Number.isFinite(p.secondary.used_pct))?100-p.secondary.used_pct:NaN);
    const hasSec=Boolean(hasPct&&Number.isFinite(secRaw));
    const secRemClamped=hasSec?Math.max(0,Math.min(100,secRaw)):100;
    const effRem=hasPct?Math.min(remClamped,secRemClamped):100;
    const barCls='q-bar'+(isExp?' q-exp':(hasPct?(effRem<=15?' q-hot':effRem<=35?' q-warn':''):''));
    const widthStr=hasPct?remClamped.toFixed(1)+'%':'0%';
    const fillCls='q-fill'+(hasPct?(remClamped<=15?' q-hot':remClamped<=35?' q-warn':'')+(hasSec&&secRemClamped<=0?' q-muted':''):'');
    const numTxt=isExp?(hasPct?Math.round(remClamped)+'% !':'! 만료'):(hasPct?Math.round(remClamped)+'%':'–');
    const numCls='q-num'+(isExp?' q-exp-txt':'');
    if(qbar&&qbar.className!==barCls)qbar.className=barCls;
    if(fill.style.width!==widthStr)fill.style.width=widthStr;
    if(fill.className!==fillCls)fill.className=fillCls;
    if(wk){
      wk.hidden=!hasSec;
      const wkWidth=hasSec?secRemClamped.toFixed(1)+'%':'0%';
      const wkCls='q-fill-wk'+(hasSec?(secRemClamped<=15?' q-wk-hot':secRemClamped<=35?' q-wk-warn':'')+(secRemClamped<=remClamped?' q-wk-top':' q-wk-dim'):'');
      if(wk.style.width!==wkWidth)wk.style.width=wkWidth;
      if(wk.className!==wkCls)wk.className=wkCls;
    }
    if(num.textContent!==numTxt)num.textContent=numTxt;
    if(num.className!==numCls)num.className=numCls;
    const aria=(p.label||p.id)+' 잔여 한도 '+(hasPct?(Math.round(remClamped)+'%'+(hasSec?' (주간 '+Math.round(secRemClamped)+'%)':'')):chipOf(p.source)[0])+(isExp?' (토큰 만료)':'');
    if(el.getAttribute('aria-label')!==aria)el.setAttribute('aria-label',aria);

    const [chipTxt,chipCls]=isExp?['토큰 만료','exp']:chipOf(p.source);
    let html='<div class="q-th"><strong>'+E(p.label||p.id)+'</strong><span class="q-chip '+chipCls+'">'+E(chipTxt)+'</span></div>';
    if(hasPct){
      html+=winRow(p.window_label||'기본',p.used_pct,p.remaining_pct,p.resets_at,hasSec?'#4fc3f7':'');
    }
    if(p.secondary&&typeof p.secondary.used_pct==='number'&&Number.isFinite(p.secondary.used_pct)){
      html+=winRow(p.secondary.window_label||'주간',p.secondary.used_pct,p.secondary.remaining_pct,p.secondary.resets_at,'#a78bfa');
    }
    if(typeof p.local_tokens==='number'&&Number.isFinite(p.local_tokens)&&p.local_tokens>0){
      html+='<div class="q-row"><div class="q-row-top"><em>최근 5시간 로컬 토큰</em><strong>'+E(fmtTokLocal(p.local_tokens))+'</strong></div></div>';
    }
    if(p.note){
      html+='<div class="q-note">'+E(p.note)+'</div>';
    }
    const chk=fmtClock(p.checked_at);
    if(chk){
      html+='<div class="q-chk">확인 '+E(chk)+'</div>';
    }
    if(tip._h!==html){tip._h=html;tip.innerHTML=html}
  }

  for(const d of DEFAULTS)renderProvider({id:d.id,label:d.label,available:false,source:'unavailable'});

  async function pollQuota(){
    clearTimeout(qTimer);qTimer=0;
    try{
      const res=await fetch('/quota.json',{cache:'no-store'});
      if(res.ok){
        const data=await res.json();
        if(data&&Array.isArray(data.providers)){
          for(const p of data.providers){
            if(p&&typeof p.id==='string')renderProvider(p);
          }
        }
      }
    }catch(_err){
      // fail-open silently
    }
    qTimer=setTimeout(pollQuota,60000);
  }

  pollQuota();
})();

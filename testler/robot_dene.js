// teyit_gir.js'i sahte 5250 ekranıyla dener: node robot_dene.js ../as400/teyit_gir.js (test_launch_kapat.py çağırır).
// Malzeme ekranı 25.12.2026'da 26-162523'ün 0 + S denemesinde görülen gerçek ekrandır.
const fs=require('fs'),vm=require('vm'); const src=fs.readFileSync(process.argv[2],'utf8');
function kos(args,o){
  o=Object.assign({cekim:null,oblig:false,takili:false,basliksiz:false,once:true},o); const out=[]; let keys=[]; let st='limits',adet='',bay='A',alan='adet',f6=0;
  const pad=(t)=>(t+' '.repeat(80)).slice(0,80);
  function ekr(){ let L=Array(24).fill(''); L[0]='  G.N.S. System News        RIENTRO ORDINI PRODUZIONE       25/12/26  COFLETK';
    if(st==='limits'){L[1]='                                Limits request';L[4]=' Order No. . . . . .        '+(o._y||'')+'  '+(o._n||'');}
    if(st==='ozet'||st==='quad'){L[1]='                                Re-entry summary';L[2]='  Ord.No.  26  162523  Ass. 10.130.4455W                   Ord.Qty       100,000';
      L[4]='  S  Prg. War.Rec.No.   War.   Cau   Re-entry date          Um       Qty decl.'; let r=5;
      if(o.once){L[r++]='      100    26 0243299   01D   RPR  17/07/26                 AD        95,000 A';}
      if(o.yeni||!o.once)L[r]='  1   '+(o.once?200:100)+'                 01D   RPR  25/12/26                 AD'+(' '.repeat(14)+adet).slice(-14)+' '+bay; o._qr=r+1;
      L[22]='  F03=Exit   F05=Restore          F10=Other row   F14=Order        F24=Total'; if(o._msg)L[21]='  '+o._msg;
      if(st==='quad'){L[11]='                                  CHECK QUADRATURE';L[18]='        F03=Exit    F06=Confirm';}}
    if(st==='mal'||st==='onay'){L[1]='                               Summary materials';
      const s=adet==='0', c=(o.cekim!==null?o.cekim:(s?'':adet+',000')).padStart(11), en=(s?'':'100,000').padStart(12);
      L[2]='  Order No  26  162523 Ass.cd  10.130.4455W              Conf.qty'+(s?'':(adet+',000').padStart(14)); L[3]='  Progress.        200';
      L[4]='  Material               War U.m.  Stock   Launch.qty     Eng.qty   Picking qty';
      if(o.basliksiz)L[4]='';
      L[5]='    10.130.4455A          REP AD      0,000     100,000'+en+c+' S';
      L[6]='    ASTA D=9 H=195,5               War.cau. SPR Um     Rej.qty';
      L[7]='    10.130.4455B          REP AD      0,000     100,000'+en+c+' S';
      L[8]='    BUSSOLA G=12 D=6,2 H=15        War.cau. SPR Um     Rej.qty';
      L[21]='  9=Warehouse'; L[22]='  F05=Restore  F12=Return                    F20=Conf.prod.       F24=Recalc.';
      if(st==='onay'){L[8]='    BUSSOLA G=12 D=   Data movimento     25  12  26';L[12]='                    F06=Conferma';}}
    if(st==='liste')L[1]='                               Summary orders';
    return L.map(pad);}
  const ps={NumRows:24,NumCols:80,CursorPosRow:5,CursorPosCol:29,GetText:(r,c,n)=>ekr()[r-1].slice(c-1,c-1+n),
    SetCursorPos(r,c){alan='bayrak';},SendKeys(k){keys.push(k);
      const ent=k.includes('[enter]');
      if(k==='[reset]'||k==='[home]')return;
      if(st==='limits'){ if(k==='[fldext]')return; if(ent){st='ozet';alan='adet';ps.CursorPosRow=6;return;} if(!o._y){o._y=k;}else o._n=k; ps.CursorPosCol=33; return;}
      if(st==='ozet'){ if(k==='[pf10]'){o.yeni=true;ekr();ps.CursorPosRow=o._qr;return;} if(k==='[fldext]')return;
        if(k==='[pf3]'){st='limits';return;}
        if(ent){ if(o.oblig){o._msg='Quantity obligatory';return;} st=bay==='S'?'quad':'mal';return;}
        ekr();ps.CursorPosRow=o._qr; if(alan==='adet')adet=k;else bay=k; return;}
      if(st==='quad'){if(k==='[pf6]')st='mal';else if(k==='[pf3]')st='ozet';return;}
      if(st==='mal'){if(ent){if(!o.takili)st='onay';}else if(k==='[pf12]')st='ozet';return;}
      if(st==='onay'){if(k==='[pf6]'){f6++;st='liste';}else if(k==='[pf12]')st='mal';return;}}};
  ps.CursorPosRow=5; class Q extends Error{}
  const W={Arguments:Object.defineProperty(i=>args[i],"length",{value:args.length}),Echo:m=>out.push(m),Quit:()=>{throw new Q()},Sleep(){},ScriptFullName:'x'};
  function AX(n){ if(n.startsWith('PCOMM'))return{SetConnectionByName(){},autECLPS:ps,autECLOIA:{WaitForInputReady(){}}};
    return{GetParentFolderName:()=>'k',FolderExists:()=>true,OpenTextFile:()=>({WriteLine(){},Close(){}})};}
  try{vm.runInNewContext(src,{WScript:W,ActiveXObject:AX});}catch(e){if(!(e instanceof Q))throw e;}
  return {son:out[out.length-1],hata:out.find(x=>/^HATA/.test(x))||'',f6,st,adet,bay};}
const L=['26','162523','10.130.4455W']; let kotu=0;
function bek(ad,r,k){const ok=k(r); if(!ok)kotu++; console.log((ok?'OK  ':'KOTU'),ad,JSON.stringify(r));}
const yok={son:0};
for(const once of [true,false]) bek('0+S kapatir, once='+once,kos([...L,'0','S','SIFIR'],{once}),r=>r.son==='SONUC=OK'&&r.f6===1&&r.adet==='0'&&r.bay==='S');
bek('ekran 0 kabul etmez',kos([...L,'0','S','SIFIR'],{oblig:true}),r=>r.son==='SONUC=IPTAL'&&/obligatory/.test(r.hata)&&r.f6===0);
bek('malzeme cekimi varsa durur',kos([...L,'0','S','SIFIR'],{cekim:'5,000'}),r=>r.son==='SONUC=IPTAL'&&/malzeme/.test(r.hata)&&r.f6===0);
bek('sutun basligi yoksa durur',kos([...L,'0','S','SIFIR'],{basliksiz:true}),r=>r.son==='SONUC=IPTAL'&&/sutunu/.test(r.hata)&&r.f6===0);
bek('Enter ilerlemezse durur',kos([...L,'0','S','SIFIR'],{takili:true}),r=>r.son==='SONUC=IPTAL'&&/ilerlemiyor/.test(r.hata)&&r.f6===0);
bek('SIFIR yoksa 0 red',kos([...L,'0','S']),r=>/gecersiz/.test(r.hata)&&r.f6===0);
bek('A ile 0 red',kos([...L,'0','A','SIFIR']),r=>/gecersiz/.test(r.hata)&&r.f6===0);
bek('SIFIR ile 5 adet normal S gibi',kos([...L,'5','S','SIFIR']),r=>r.son==='SONUC=OK'&&r.adet==='5');
bek('normal A teyit',kos([...L,'12','A']),r=>r.son==='SONUC=OK'&&r.f6===1&&r.bay==='A');
bek('normal S teyit',kos([...L,'12','S']),r=>r.son==='SONUC=OK'&&r.f6===1&&r.bay==='S');
process.exit(kotu?1:0);

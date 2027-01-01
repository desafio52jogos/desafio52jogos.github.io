// Desenha todas as assinaturas com o próprio site e salva em assinaturas/.
// Só regrava o que mudou (jogos, foto, badges ou desenho). Quem roda é a ação "Gerar assinaturas".
import {createServer} from 'node:http';
import {createHash} from 'node:crypto';
import {readFileSync,writeFileSync,existsSync,mkdirSync} from 'node:fs';
import {dirname,extname,normalize} from 'node:path';
import puppeteer from 'puppeteer-core';

const REG='assinaturas/registro.json';
const antes=existsSync(REG)?JSON.parse(readFileSync(REG)):{},agora={};
const hash=(...p)=>{const h=createHash('sha1');for(const x of p)h.update(x);return h.digest('hex').slice(0,16)};
const tipo={'.html':'text/html; charset=utf-8','.json':'application/json','.js':'text/javascript','.png':'image/png','.jpg':'image/jpeg'};
const srv=createServer((q,r)=>{try{const f='.'+normalize(decodeURIComponent(q.url.split('?')[0])).replace(/\/$/,'/index.html');const b=readFileSync(f);r.writeHead(200,{'Content-Type':tipo[extname(f)]||'application/octet-stream'});r.end(b)}catch{r.writeHead(404);r.end()}});
await new Promise(ok=>srv.listen(0,'127.0.0.1',ok));
const nav=await puppeteer.launch({executablePath:process.env.CHROME||'/usr/bin/google-chrome',args:['--no-sandbox']});
try{
 const pg=await nav.newPage();
 if(process.env.PREPARA)await (await import(process.env.PREPARA)).default(pg);
 await pg.goto(`http://127.0.0.1:${srv.address().port}/`,{waitUntil:'domcontentloaded'});
 await pg.waitForFunction(()=>document.getElementById('load').hidden,{timeout:60000});
 const fonte=await pg.evaluate(async()=>{for(let i=0;i<5;i++){const l=await Promise.all([400,600,800].map(w=>document.fonts.load(w+' 20px Saira','Aç0').catch(()=>[])));if(l.every(x=>x.length))return true;await new Promise(r=>setTimeout(r,2000))}return false});
 if(!fonte)throw new Error('A fonte Saira não carregou. Nada foi alterado; rode a ação de novo.');
 const {lista,codigo}=await pg.evaluate(()=>({lista:ASSINATURAS.lista(),codigo:ASSINATURAS.codigo()}));
 const arte=hash(codigo,...'logo trofeu participou b26 b52 b70 b100 b150 c-retro c-antenado c-fa c-ecletico c-maratona c-campeao c-veterano c-lenda'.split(' ').map(n=>readFileSync(n+'.png')));
 let n=0;const semFoto=new Set();
 for(const s of lista){
  const foto=s.foto&&existsSync(s.foto)?readFileSync(s.foto):'';if(!foto)semFoto.add(s.j);
  const h=hash(arte,JSON.stringify(s.dados),foto);
  const novos=[];
  for(const a of s.arqs){if(a in agora)throw new Error('Dois jogadores com o mesmo arquivo: '+a);agora[a]=h;if(antes[a]!==h||!existsSync(a))novos.push(a)}
  if(!novos.length)continue;
  const png=Buffer.from((await pg.evaluate(x=>ASSINATURAS.png(x),s)).split(',')[1],'base64');
  for(const a of novos){mkdirSync(dirname(a),{recursive:true});writeFileSync(a,png);n++}
 }
 // Links antigos continuam no ar mesmo que a pessoa saia da lista.
 writeFileSync(REG,JSON.stringify({...antes,...agora},null,0).replace(/,"/g,',\n"'));
 console.log(`${Object.keys(agora).length} assinaturas, ${n} gravadas agora.`);
 if(semFoto.size)console.log('Sem foto no site (saem com as iniciais): '+[...semFoto].join(', '));
}finally{await nav.close();srv.close()}

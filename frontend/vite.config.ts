import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

// Optional Miaoda artifact layout. No account or application identifier in this repository.
function miaodaOutput(): Plugin {
  return { name:'miaoda-output',apply:'build',closeBundle() {
    const root=path.resolve(import.meta.dirname,'dist'),client=path.join(root,'client');
    const output=path.join(root,'output'),resources=path.join(root,'output_resource');
    fs.rmSync(output,{recursive:true,force:true});fs.rmSync(resources,{recursive:true,force:true});
    fs.mkdirSync(output,{recursive:true});
    for (const name of fs.readdirSync(client)) if(name!=='assets')fs.cpSync(path.join(client,name),path.join(output,name),{recursive:true});
    fs.cpSync(path.join(client,'assets'),path.join(resources,'assets'),{recursive:true});
    fs.writeFileSync(path.join(output,'routes.json'),JSON.stringify([{path:'/',file:'index.html'}]));
  }};
}
function regression(): Plugin {
  return {name:'input-regression',apply:'serve',configureServer(server) {
    if(process.env.VOICE_INPUT_REGRESSION!=='1')return;
    const stats={count:0,deepseekMatches:false,minimaxMatches:false,voice:'',personaMatches:false};
    server.middlewares.use('/__input_regression/token',(req,res)=>{
      let text='';req.on('data',chunk=>text+=chunk);req.on('end',()=>{
        const body=JSON.parse(text);stats.count++;stats.deepseekMatches=body.apiKey==='sk-placeholder-input-test-not-a-real-key';
        stats.personaMatches=body.persona==='你是测试口语教练，每次只问一个问题。';
        stats.minimaxMatches=body.minimaxKey==='minimax-placeholder-input-not-real';stats.voice=body.minimaxVoice||'';
        res.statusCode=200;res.setHeader('Content-Type','application/json');res.end(JSON.stringify({testOk:true,serverUrl:'ws://127.0.0.1:7880',participantToken:''}));
      });
    });
    server.middlewares.use('/__input_regression/voices',(req,res)=>{
      let text='';req.on('data',chunk=>text+=chunk);req.on('end',()=>{
        const body=JSON.parse(text);res.setHeader('Content-Type','application/json');
        if(body.minimaxKey!=='minimax-placeholder-input-not-real'){res.statusCode=502;res.end(JSON.stringify({error:'minimax_key_rejected'}));return;}
        res.end(JSON.stringify({voices:[{id:'test-clone-voice',name:'我的克隆测试音色',kind:'cloned',description:'模拟音色，仅供测试'},{id:'test-system-voice',name:'系统测试女声',kind:'system',description:''}]}));
      });
    });
    server.middlewares.use('/__input_regression/health',(_req,res)=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify({ok:true,activeCalls:0,maxCalls:2}));});
    server.middlewares.use('/__input_regression/result',(_req,res)=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify(stats));});
  }};
}
export default defineConfig(({command})=>({
  plugins:[react(),tailwindcss(),miaodaOutput(),regression()],
  base:command==='build'?(process.env.MIAODA_RESOURCE_CDN_PREFIX||process.env.MIAODA_CLIENT_BASE_PATH||'/'):'/',
  define:{'import.meta.env.VOICE_INPUT_REGRESSION':JSON.stringify(command==='serve'&&process.env.VOICE_INPUT_REGRESSION==='1')},
  resolve:{alias:{'@':path.resolve(import.meta.dirname,'src')}},
  build:{outDir:'dist/client'},
  server:{host:'127.0.0.1',port:5173,strictPort:true},
}));

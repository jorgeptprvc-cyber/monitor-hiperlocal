// Protege PrimizIA con contraseña: cifra el panel (AES-GCM, clave
// derivada con PBKDF2) y el histórico. La contraseña llega por la
// variable de entorno PRIMIZIA_PASSWORD (secreto de GitHub Actions);
// nunca se escribe en el repositorio.
const fs = require('fs');
const crypto = require('crypto');

const password = process.env.PRIMIZIA_PASSWORD;
if (!password) { console.error('Falta PRIMIZIA_PASSWORD'); process.exit(1); }
const ITER = 310000;

function cifrar(texto) {
  const salt = crypto.randomBytes(16);
  const iv = crypto.randomBytes(12);
  const clave = crypto.pbkdf2Sync(password, salt, ITER, 32, 'sha256');
  const c = crypto.createCipheriv('aes-256-gcm', clave, iv);
  const datos = Buffer.concat([c.update(texto, 'utf8'), c.final()]);
  const tag = c.getAuthTag();
  return { salt: salt.toString('base64'), iv: iv.toString('base64'),
           datos: Buffer.concat([datos, tag]).toString('base64') };
}
function descifrar(obj) {
  const salt = Buffer.from(obj.salt, 'base64');
  const iv = Buffer.from(obj.iv, 'base64');
  const todo = Buffer.from(obj.datos, 'base64');
  const datos = todo.subarray(0, todo.length - 16);
  const tag = todo.subarray(todo.length - 16);
  const clave = crypto.pbkdf2Sync(password, salt, ITER, 32, 'sha256');
  const d = crypto.createDecipheriv('aes-256-gcm', clave, iv);
  d.setAuthTag(tag);
  return Buffer.concat([d.update(datos), d.final()]).toString('utf8');
}

const modo = process.argv[2];
if (modo === 'cifrar-panel') {
  const html = fs.readFileSync('index.html', 'utf8');
  const carga = JSON.stringify(cifrar(html));
  const pagina = `<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>PrimizIA — acceso</title>
<style>body{font-family:system-ui,sans-serif;margin:0;min-height:100vh;display:grid;place-items:center;background:#f7f4ee;color:#1c1a17}
.caja{background:#fff;border:1px solid #e3ddd2;border-radius:16px;padding:2rem;max-width:340px;width:90%;text-align:center}
h1{margin:0 0 .3rem;font-size:2rem} h1 span{color:#b3261e}
p{color:#6b655c} input{width:100%;box-sizing:border-box;padding:.7rem;border:1px solid #ccc;border-radius:10px;font-size:1rem}
button{width:100%;margin-top:.7rem;padding:.7rem;border:0;border-radius:10px;background:#1c1a17;color:#fff;font-size:1rem;cursor:pointer}
#error{color:#b3261e;min-height:1.2em}</style></head>
<body><div class="caja"><h1>Primiz<span>IA</span></h1>
<p>Monitor de fuentes hiperlocales.<br>Introduce la contraseña para entrar.</p>
<input id="clave" type="password" placeholder="Contraseña" autocomplete="current-password">
<button id="entrar">Entrar</button><p id="error"></p></div>
<script>
const carga=${carga};
const b64=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
async function entrar(){
  const clave=document.getElementById('clave').value;
  const error=document.getElementById('error');
  try{
    const material=await crypto.subtle.importKey('raw',new TextEncoder().encode(clave),'PBKDF2',false,['deriveKey']);
    const key=await crypto.subtle.deriveKey(
      {name:'PBKDF2',salt:b64(carga.salt),iterations:${ITER},hash:'SHA-256'},
      material,{name:'AES-GCM',length:256},false,['decrypt']);
    const claro=await crypto.subtle.decrypt({name:'AES-GCM',iv:b64(carga.iv)},key,b64(carga.datos));
    sessionStorage.setItem('primizia-clave',clave);
    document.open();document.write(new TextDecoder().decode(claro));document.close();
  }catch(e){ error.textContent='Contraseña incorrecta.'; }
}
document.getElementById('entrar').addEventListener('click',entrar);
document.getElementById('clave').addEventListener('keydown',e=>{if(e.key==='Enter')entrar();});
const guardada=sessionStorage.getItem('primizia-clave');
if(guardada){document.getElementById('clave').value=guardada;entrar();}
</script></body></html>`;
  fs.writeFileSync('index.html', pagina);
  console.log('Panel cifrado');
} else if (modo === 'cifrar-estado') {
  fs.writeFileSync('novedades.json.enc',
    JSON.stringify(cifrar(fs.readFileSync('novedades.json', 'utf8'))));
  console.log('Histórico cifrado');
} else if (modo === 'descifrar-estado') {
  fs.writeFileSync('novedades.json',
    descifrar(JSON.parse(fs.readFileSync('novedades.json.enc', 'utf8'))));
  console.log('Histórico descifrado');
} else {
  console.error('Uso: node proteger.js cifrar-panel|cifrar-estado|descifrar-estado');
  process.exit(1);
}

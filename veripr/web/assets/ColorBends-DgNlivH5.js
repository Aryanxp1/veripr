import{j as J}from"./index-BZz03zEu.js";import{b as n}from"./react-D-0ZoiCv.js";import{V as c,S as K,O as Q,P as Z,a as A,b as ee,M as te,W as oe,c as ne,C as re}from"./three-jV2mhu7L.js";const p=8,ae=`
#define MAX_COLORS ${p}
uniform vec2 uCanvas;
uniform float uTime;
uniform float uSpeed;
uniform vec2 uRot;
uniform int uColorCount;
uniform vec3 uColors[MAX_COLORS];
uniform int uTransparent;
uniform float uScale;
uniform float uFrequency;
uniform float uWarpStrength;
uniform vec2 uPointer;
uniform float uMouseInfluence;
uniform float uParallax;
uniform float uNoise;
uniform int uIterations;
uniform float uIntensity;
uniform float uBandWidth;
varying vec2 vUv;

void main() {
  float t = uTime * uSpeed;
  vec2 p = vUv * 2.0 - 1.0;
  p += uPointer * uParallax * 0.1;
  vec2 rp = vec2(p.x * uRot.x - p.y * uRot.y, p.x * uRot.y + p.y * uRot.x);
  vec2 q = vec2(rp.x * (uCanvas.x / uCanvas.y), rp.y);
  q /= max(uScale, 0.0001);
  q /= 0.5 + 0.2 * dot(q, q);
  q += 0.2 * cos(t) - 7.56;
  vec2 toward = (uPointer - rp);
  q += toward * uMouseInfluence * 0.2;

  for (int j = 0; j < 5; j++) {
    if (j >= uIterations - 1) break;
    vec2 rr = sin(1.5 * (q.yx * uFrequency) + 2.0 * cos(q * uFrequency));
    q += (rr - q) * 0.15;
  }

  vec3 col = vec3(0.0);
  float a = 1.0;

  if (uColorCount > 0) {
    vec2 s = q;
    vec3 sumCol = vec3(0.0);
    float cover = 0.0;
    for (int i = 0; i < MAX_COLORS; ++i) {
      if (i >= uColorCount) break;
      s -= 0.01;
      vec2 r = sin(1.5 * (s.yx * uFrequency) + 2.0 * cos(s * uFrequency));
      float m0 = length(r + sin(5.0 * r.y * uFrequency - 3.0 * t + float(i)) / 4.0);
      float kBelow = clamp(uWarpStrength, 0.0, 1.0);
      float kMix = pow(kBelow, 0.3);
      float gain = 1.0 + max(uWarpStrength - 1.0, 0.0);
      vec2 disp = (r - s) * kBelow;
      vec2 warped = s + disp * gain;
      float m1 = length(warped + sin(5.0 * warped.y * uFrequency - 3.0 * t + float(i)) / 4.0);
      float m = mix(m0, m1, kMix);
      float w = 1.0 - exp(-uBandWidth / exp(uBandWidth * m));
      sumCol += uColors[i] * w;
      cover = max(cover, w);
    }
    col = clamp(sumCol, 0.0, 1.0);
    a = uTransparent > 0 ? cover : 1.0;
  } else {
    vec2 s = q;
    for (int k = 0; k < 3; ++k) {
      s -= 0.01;
      vec2 r = sin(1.5 * (s.yx * uFrequency) + 2.0 * cos(s * uFrequency));
      float m0 = length(r + sin(5.0 * r.y * uFrequency - 3.0 * t + float(k)) / 4.0);
      float kBelow = clamp(uWarpStrength, 0.0, 1.0);
      float kMix = pow(kBelow, 0.3);
      float gain = 1.0 + max(uWarpStrength - 1.0, 0.0);
      vec2 disp = (r - s) * kBelow;
      vec2 warped = s + disp * gain;
      float m1 = length(warped + sin(5.0 * warped.y * uFrequency - 3.0 * t + float(k)) / 4.0);
      float m = mix(m0, m1, kMix);
      col[k] = 1.0 - exp(-uBandWidth / exp(uBandWidth * m));
    }
    a = uTransparent > 0 ? max(max(col.r, col.g), col.b) : 1.0;
  }

  col *= uIntensity;

  if (uNoise > 0.0001) {
    float n = fract(sin(dot(gl_FragCoord.xy + vec2(uTime), vec2(12.9898, 78.233))) * 43758.5453123);
    col += (n - 0.5) * uNoise;
    col = clamp(col, 0.0, 1.0);
  }

  vec3 rgb = (uTransparent > 0) ? col * a : col;
  gl_FragColor = vec4(rgb, a);
}
`,ue=`
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = vec4(position, 1.0);
}
`;function ce({className:L="",style:j,rotation:_=90,speed:h=.2,colors:g=[],transparent:d=!0,autoRotate:z=0,scale:C=1,frequency:w=1,warpStrength:R=1,mouseInfluence:x=1,parallax:y=.5,noise:q=.15,iterations:S=1,intensity:M=1.5,bandWidth:k=6}){const F=n.useRef(null),N=n.useRef(null),f=n.useRef(null),B=n.useRef(null),X=n.useRef(null),U=n.useRef(_),V=n.useRef(z),P=n.useRef(new c(0,0)),G=n.useRef(new c(0,0)),$=n.useRef(8);return n.useEffect(()=>{const t=F.current;if(!t)return;const m=new K,l=new Q(-1,1,1,-1,0,1),a=new Z(2,2),e=Array.from({length:p},()=>new A(0,0,0)),r=new ee({vertexShader:ue,fragmentShader:ae,uniforms:{uCanvas:{value:new c(1,1)},uTime:{value:0},uSpeed:{value:h},uRot:{value:new c(1,0)},uColorCount:{value:0},uColors:{value:e},uTransparent:{value:d?1:0},uScale:{value:C},uFrequency:{value:w},uWarpStrength:{value:R},uPointer:{value:new c(0,0)},uMouseInfluence:{value:x},uParallax:{value:y},uNoise:{value:q},uIterations:{value:S},uIntensity:{value:M},uBandWidth:{value:k}},premultipliedAlpha:!0,transparent:!0});B.current=r;const D=new te(a,r);m.add(D);const o=new oe({antialias:!1,powerPreference:"high-performance",alpha:!0});N.current=o,o.outputColorSpace=ne,o.setPixelRatio(Math.min(window.devicePixelRatio||1,2)),o.setClearColor(0,d?0:1),o.domElement.style.width="100%",o.domElement.style.height="100%",o.domElement.style.display="block",t.appendChild(o.domElement);const I=new re,W=()=>{const s=t.clientWidth||1,u=t.clientHeight||1;o.setSize(s,u,!1),r.uniforms.uCanvas.value.set(s,u)};W();let i=null;"ResizeObserver"in window&&(i=new ResizeObserver(W),i.observe(t),X.current=i);const b=s=>{const u=t.getBoundingClientRect(),O=(s.clientX-u.left)/Math.max(1,u.width)*2-1,v=-((s.clientY-u.top)/Math.max(1,u.height)*2-1);P.current.set(O,v)};t.addEventListener("pointermove",b);const E=()=>{const s=I.getDelta(),u=I.elapsedTime;r.uniforms.uTime.value=u;const v=(U.current%360+V.current*u)*Math.PI/180;r.uniforms.uRot.value.set(Math.cos(v),Math.sin(v));const T=G.current,H=P.current,Y=Math.min(1,s*$.current);T.lerp(H,Y),r.uniforms.uPointer.value.copy(T),o.render(m,l),f.current=requestAnimationFrame(E)};return f.current=requestAnimationFrame(E),()=>{f.current!==null&&cancelAnimationFrame(f.current),t.removeEventListener("pointermove",b),i&&i.disconnect(),a.dispose(),r.dispose(),o.dispose(),o.forceContextLoss(),o.domElement.parentElement===t&&t.removeChild(o.domElement)}},[k,w,M,S,x,q,y,C,h,d,R]),n.useEffect(()=>{const t=B.current;if(!t)return;const m=a=>{const e=a.replace("#","").trim(),r=e.length===3?[parseInt(e[0]+e[0],16),parseInt(e[1]+e[1],16),parseInt(e[2]+e[2],16)]:[parseInt(e.slice(0,2),16),parseInt(e.slice(2,4),16),parseInt(e.slice(4,6),16)];return new A(r[0]/255,r[1]/255,r[2]/255)},l=g.filter(Boolean).slice(0,p).map(m);for(let a=0;a<p;a++){const e=t.uniforms.uColors.value[a];a<l.length?e.copy(l[a]):e.set(0,0,0)}t.uniforms.uColorCount.value=l.length},[g]),J.jsx("div",{ref:F,className:`color-bends-container ${L}`,style:j})}export{ce as default};

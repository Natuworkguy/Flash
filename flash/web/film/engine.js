/* The film engine: draws one frame of the live music video from what the
   director says is in it (a place, its light and weather, people, a
   camera), with WebGL2. Any moment can be drawn again just as it was, so
   the video saved is the one that was watched. */
(function (root) {
  "use strict";
  const F = root.FlashFilm, { V, M, clamp } = F;

  const LIGHTS = 10;

  // Shared by everything that needs the sky, the mist or the lamps.
  const COMMON = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D; precision highp sampler2DShadow; precision highp int; precision highp sampler2DShadow;
uniform vec3 uEye, uSun, uSunCol, uZen, uHor, uGlow; uniform vec4 uAir; uniform vec4 uSky; uniform vec4 uBeat; uniform float uTime; uniform vec4 uWet; uniform vec4 uAcc;
uniform vec4 uLp[${LIGHTS}]; uniform vec4 uLc[${LIGHTS}];
float h1(vec2 p){ p=fract(p*vec2(123.34,456.21)); p+=dot(p,p+45.32); return fract(p.x*p.y); }
float rnd(vec2 p){ uvec2 v=uvec2(ivec2(p))*1664525u+1013904223u; v.x+=v.y*1664525u; v.y+=v.x*1664525u; v^=v>>16u; v.x+=v.y*1664525u; v.y+=v.x*1664525u; v^=v>>16u; return float(v.x>>8)*(1./16777216.); }
float h1(float p){ return fract(sin(p*91.345)*47453.5453); }
float vn(vec2 p){ vec2 i=floor(p),f=fract(p); f=f*f*(3.-2.*f); return mix(mix(h1(i),h1(i+vec2(1,0)),f.x),mix(h1(i+vec2(0,1)),h1(i+vec2(1,1)),f.x),f.y); }
float fb(vec2 p){ float a=.5,s=0.; for(int i=0;i<4;i++){ s+=a*vn(p); p=mat2(1.6,1.2,-1.2,1.6)*p+7.3; a*=.5; } return s; }
float lum(vec3 c){ return dot(c,vec3(.2126,.7152,.0722)); }
// The air's own colour looking along d: the sky without its stars or clouds.
vec3 air(vec3 d){ float h=max(d.y,0.); vec3 c=mix(uHor,uZen,1.-exp(-h*uSky.x)); float s=max(dot(normalize(vec3(d.x,max(d.y,-.02),d.z)),uSun),0.); c+=uGlow*(.32*pow(s,5.)+.7*pow(s,40.))*exp(-h*1.5); return c; }
vec3 sky(vec3 d){
  vec3 c=air(d); float s=max(dot(d,uSun),0.), night=uSky.y;
  if(d.y>-.05){
    vec2 q=d.xz/(max(d.y,.0)+.16);
    if(uSky.z>0.){ // clouds, lit from where the sun is
      vec2 w=q*.55+vec2(uTime*.004,uTime*.0025); float n=fb(w*1.7+fb(w*2.6)*.9), m=fb(w*1.7+uSun.xz*.09+fb(w*2.6+uSun.xz*.05)*.9);
      float a=smoothstep(.78-uSky.z*.52,1.02-uSky.z*.42,n)*smoothstep(-.02,.16,d.y);
      float li=clamp(.5+(n-m)*5.,0.,1.); vec3 cc=mix(uHor*.55+uZen*.35,uHor*.9+uSunCol*.10*(.4+2.2*pow(s,6.))+uGlow*.5,li);
      c=mix(c,cc,a*.88); night*=1.-a;
    }
    if(night>0.){ vec2 g=vec2(atan(d.x,d.z),d.y)*vec2(120.,150.); vec2 id=floor(g); float r=h1(id); vec2 f=fract(g)-.5-(vec2(h1(id+3.1),h1(id+7.7))-.5)*.7; c+=night*step(.93,r)*smoothstep(.09,.0,length(f))*(.35+.65*h1(id+1.3))*smoothstep(.0,.25,d.y)*vec3(.85,.93,1.1); }
    if(uSky.w>0.){ float x=q.x*.7+fb(q*.35+uTime*.03)*1.7; float b=pow(max(0.,1.-abs(sin(x*1.3+q.y*.25))),7.)*smoothstep(.08,.3,d.y)*smoothstep(.95,.45,d.y); c+=uSky.w*b*(.55+.45*vn(vec2(x*16.,uTime*.4)))*mix(vec3(.05,.75,.42),vec3(.32,.16,.75),smoothstep(.25,.75,d.y))*(.8+.5*uBeat.w); }
  }
  c+=uSunCol*(smoothstep(.99955,.99985,dot(d,uSun))*uSun.y*0.+smoothstep(uWet.w,uWet.w+.00025,dot(d,uSun))*6.)*(1.-.0*s);
  return c;
}
// The mist between the eye and a point at distance t along d: how much
// gets through, and what light it holds (the sky's, and a halo round
// every lamp).
vec4 mist(vec3 d,float t){
  float k=uAir.x, b=uAir.y; float y=uEye.y, dy=d.y; if(abs(dy)<1e-4) dy=1e-4;
  float od=k*exp(-b*max(y-uAir.z,-4.))*(1.-exp(-b*dy*t))/(b*dy); od=clamp(od,0.,9.); float T=exp(-od);
  vec3 c=air(normalize(vec3(d.x,max(d.y,0.)*.6+.03,d.z)))*(1.-T)*uAir.w;
  for(int i=0;i<${LIGHTS};i++){ if(uLp[i].w<=0.) continue; vec3 q=uLp[i].xyz-uEye; float e=dot(q,d); float r=sqrt(max(dot(q,q)-e*e,.02)); float a=(atan((t-e)/r)-atan(-e/r))/r; c+=uLc[i].rgb*a*uLc[i].w*exp(-k*max(e,0.)*.6)*.022; }
  return vec4(c,T);
}
`;

  const VS = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D; precision highp sampler2DShadow; precision highp int;
layout(location=0) in vec3 aP; layout(location=1) in vec3 aN; layout(location=2) in vec3 aC; layout(location=3) in vec4 aM;
layout(location=4) in vec4 aI; layout(location=5) in vec4 aJ; layout(location=6) in vec4 aB;
uniform mat4 uVP, uModel; uniform mat4 uBone[16]; uniform int uMode; uniform float uTime; uniform vec4 uWind; uniform vec4 uBeat; uniform vec3 uTint;
out vec3 vW, vN, vC; out vec4 vM; out vec3 vL;
void main(){
  vec3 p=aP, n=aN; vC=aC*aC; vM=vec4(floor(aM.x*255.+.5),aM.yzw); vL=aP;
  if(uMode==1){ // a person, bent by two bones at each point
    mat4 A=uBone[int(aB.x+.5)], B=uBone[int(aB.y+.5)]; float w=aB.z; vec4 q=vec4(p,1.); vec3 a=(A*q).xyz, b=(B*q).xyz; vec3 r=mix(b,a,w); vec3 m=mix(mat3(B)*n,mat3(A)*n,w);
    if(aB.w>0.){ vec3 h=(uBone[0]*q).xyz; float o=.55*(1.-aB.w); r=mix(r,h,o+.12); float s=aB.w*.05; r.xz+=vec2(sin(uTime*2.3+p.y*7.+p.x*9.),cos(uTime*1.9+p.y*6.))*s*(.4+uWind.z)+uWind.xy*aB.w*.10; }
    p=r; n=m; vC=aC; vM=vec4(6.,aM.x,0.,1.);
  } else if(uMode==2){ // many of the same, each at its own spot (the crowd)
    float f=aJ.x, up=aJ.y; float ph=uBeat.x; float j=max(0.,sin((ph+f*.18)*6.28318))*aJ.z; float arm=smoothstep(1.32,1.75,p.y)*step(.0,1.);
    p.xz+=vec2(sin(ph*3.14159+f*6.),0.)*.05*p.y; p.x+=arm*sin(ph*3.14159+f*9.)*.09; float c=cos(aI.w),s=sin(aI.w); p*=up; p=vec3(p.x*c+p.z*s,p.y,-p.x*s+p.z*c); n=vec3(n.x*c+n.z*s,n.y,-n.x*s+n.z*c); p+=aI.xyz; p.y+=j*.17;
    vM=vec4(6.,.1,0.,.5); vC=vec3(.02,.02,.025)*(.5+aJ.w);
  } else {
    p=(uModel*vec4(p,1.)).xyz; n=mat3(uModel)*n; vC*=uTint;
    if(vM.x==5.||vM.x==10.){ float k=vM.y; vec2 g=p.xz*.09; float w=sin(uTime*1.3+g.x*3.+g.y*2.)+.55*sin(uTime*2.7+g.x*7.-g.y*5.)+.3*sin(uTime*5.1+p.x*2.+vM.z*20.); p.xz+=uWind.xy*k*(.55+.45*w)+vec2(w,-w)*.04*k; p.y-=k*k*.10*length(uWind.xy); }
  }
  vW=p; vN=n; gl_Position=uVP*vec4(p,1.);
}`;

  const FS = COMMON + `
in vec3 vW, vN, vC; in vec4 vM; in vec3 vL; layout(location=0) out vec4 o;
uniform sampler2DShadow uShadow; uniform mat4 uSVP; uniform sampler2D uMirror; uniform vec4 uSize; uniform vec4 uRoad; uniform float uCarry; uniform float uClip; uniform vec4 uGround; uniform vec3 uGround2; uniform vec4 uFeet[4];
float shade(vec3 p,vec3 n){ vec4 q=uSVP*vec4(p+n*.06,1.); vec3 c=q.xyz*.5+.5; if(c.x<0.||c.x>1.||c.y<0.||c.y>1.||c.z>1.) return 1.; float s=0.,e=1./2048.; float a=rnd(gl_FragCoord.xy)*1.571; vec2 r=vec2(cos(a),sin(a))*e; for(int i=0;i<4;i++){ s+=texture(uShadow,vec3(c.xy+r*.9,c.z-.0009))+texture(uShadow,vec3(c.xy+(r+r.yx*vec2(1.,-1.))*1.3,c.z-.0009)); r=vec2(-r.y,r.x); } return s*.125; }
vec3 back(vec2 uv,float rough,float stretch){ vec3 s=vec3(0.); float w=0.; float j=rnd(gl_FragCoord.xy); for(int i=0;i<6;i++){ float t=(float(i)+j)/6.; float a=1.-abs(t-.45)*1.3; s+=min(textureLod(uMirror,clamp(uv+vec2(0.,(t-.45)*stretch),.002,.998),rough).rgb,vec3(14.))*a; w+=a; } return s/w; }
// A lit window looks into a room: a back wall, a ceiling light, sometimes a curtain or someone's shadow.
vec3 room(vec2 id,vec2 f,vec3 dir,vec3 n){ float r=h1(id+3.7), q=h1(id*1.7+9.1); vec3 warm=mix(vec3(1.,.62,.28),vec3(1.,.8,.52),q); if(r>.8) warm=vec3(.55,.75,1.); if(r<.05) warm=vec3(1.,.28,.3); float g=.35+.65*smoothstep(0.,1.,f.y); g*=.7+.5*exp(-8.*dot(f-vec2(.3+.4*q,.9),f-vec2(.3+.4*q,.9))); float cur=step(.62,q)*smoothstep(.36,.30,abs(f.x-.5)>.2?0.:1.)*.0+1.; if(q>.55&&(f.x<.2+.12*r||f.x>.8-.12*r)) cur=.42; if(q<.28&&f.y>.35+r*.5) cur=.55; return warm*g*cur*(.25+.75*r); }
void main(){
  if(uClip>0.&&vW.y<uClip-.02) discard;
  vec3 e=vW-uEye; float t=length(e); vec3 d=e/t; vec3 N=normalize(vN+vec3(0.,1e-5,0.)); int k=int(vM.x+.5); if(k==10&&t<2.&&(t<1.2||rnd(gl_FragCoord.xy)>(t-1.2)/.8)) discard; vec3 al=vC; float gloss=.08, F0=.035, ao=vM.w, wrap=0., glow=0.; vec3 em=vec3(0.); float carry=uCarry; vec3 R; bool two=(k==5||k==10); if(two&&dot(N,d)>0.) N=-N;
  float nv=clamp(dot(N,-d),0.,1.); float refl=0.; vec3 mirror=vec3(0.);
  if(k==1){ // a building's face
    float seed=floor(vM.z*255.+.5); vec2 u; if(abs(N.y)<.5){ vec3 tn=normalize(vec3(N.z,0.,-N.x)); u=vec2(dot(vW,tn),vW.y); float fw=2.1+1.7*h1(seed), fh=3.1+.5*h1(seed+4.); vec2 g=u/vec2(fw,fh); vec2 id=floor(g), f=fract(g);
      float px=max(fwidth(g.x),fwidth(g.y)); vec2 m=vec2(.16+.1*h1(seed+2.),.2); if(h1(seed+8.)>.62) m=vec2(.03,.24); if(h1(seed+8.)<.2) m=vec2(.27,.10);
      vec2 a=smoothstep(m-px,m+px,f)*smoothstep(m-px,m+px,1.-f); float w=a.x*a.y; float mull=1.-smoothstep(.02+px,.02,abs(f.x-.5))*.8; w*=mull; w=mix(w,(1.-2.*m.x)*(1.-2.*m.y),smoothstep(.16,.42,px));
      float on=h1(id+seed*3.1), th=vM.y; float blink=step(.985,h1(id+seed+floor(uBeat.x*.25)))*uAcc.w; float lit=step(on,th+blink*.8); lit=mix(lit,th*(.55+.9*h1(floor(id/3.)+seed)),smoothstep(.22,.62,px));
      vec2 fi=clamp((f-m)/(1.-2.*m),0.,1.); vec3 rm=mix(room(id+seed,fi,d,N),vec3(1.,.7,.42)*.42,smoothstep(.18,.5,px)); em+=rm*lit*w*2.1*uAcc.x;
      float brick=.82+.18*vn(u*vec2(3.,9.))+.0; al*=brick*(1.-.25*smoothstep(.0,.05,abs(f.y-.02)<.03?.05:0.)); al*=.75+.25*vn(u*.35+seed); al*=1.-.5*smoothstep(.5,0.,abs(fract(u.y*.02)-.5))*0.;
      al=mix(al,vec3(.012,.016,.022),w); gloss=mix(.03,.75,w); F0=mix(.03,.09,w); }
  } else if(k==2){ float amp=vM.y*22.; float mode=floor(vM.z*8.+.5); float p=floor(vM.w*4.+.5)*.25; float g=1.; if(mode==1.) g=.25+1.5*uBeat.y; else if(mode==2.) g=.2+1.7*uBeat.z; else if(mode==3.) g=step(.5,fract(uBeat.x*.5+p)); else if(mode==4.) g=.5+1.7*pow(max(0.,1.-abs(fract(uBeat.x*.25-p+.5)-.5)*5.),2.); else if(mode==5.) g=.85+.3*step(.08,vn(vec2(uTime*13.,p*90.)))-.25; em=al*amp*g; al=vec3(0.); ao=1.; F0=.02;
  } else if(k==3||k==4||k==8){
    vec2 w=vW.xz;
    if(k==3){ float g=vn(w*9.)*.5+vn(w*38.)*.5; al=mix(uGround.rgb,uGround.rgb*1.6,g*.7)*(.7+.5*fb(w*.4)); float x=abs(w.x)-uRoad.x; float worn=.35+.65*smoothstep(.3,.62,vn(w*2.7)); if(uRoad.y>0.){ float dash=step(fract(w.y/9.),.38)*smoothstep(.09,.07,abs(w.x)); float side=smoothstep(.09,.07,abs(abs(w.x)-uRoad.x+.35)); al=mix(al,vec3(.55,.52,.45),max(dash*step(uRoad.y,1.5),side*step(1.5,uRoad.y)+step(1.5,uRoad.y)*dash)*worn*.8); }
      float crossing=uRoad.z>0.?step(abs(mod(w.y+uRoad.z*.5,uRoad.z)-uRoad.z*.5),2.2)*step(.5,fract(w.x/1.25))*step(abs(w.x),uRoad.x):0.; al=mix(al,vec3(.55,.55,.52),crossing*worn*.8);
      float pud=smoothstep(.62-.42*uWet.x,.80-.36*uWet.x,fb(w*.33+4.)+.05*vn(w*6.)); float wet=uWet.x*(.35+.65*pud); al*=1.-.55*wet; gloss=mix(.1,.96,wet); refl=wet; F0=.03;
      vec2 rp=vec2(0.); if(uWet.y>0.){ for(int i=0;i<2;i++){ vec2 c=w*(2.2+float(i)*1.7); vec2 id=floor(c); float ph=fract(uTime*1.4+h1(id+float(i)*9.)); vec2 q=fract(c)-.5-(vec2(h1(id+2.),h1(id+5.))-.5)*.5; float l=length(q); rp+=normalize(q+1e-4)*sin(l*42.-ph*26.)*exp(-l*9.)*(1.-ph)*uWet.y*pud*.10; } }
      N=normalize(vec3(rp.x+(vn(w*1.7)-.5)*.03+(vn(w*21.)-.5)*.05*(1.-pud),1.,rp.y+(vn(w*1.7+9.)-.5)*.03+(vn(w*21.+4.)-.5)*.05*(1.-pud)));
      vec2 uv=gl_FragCoord.xy*uSize.zw+N.xz*vec2(.9,1.2)/(1.+t*.05); float r1=mix(4.,.6,pud); mirror=back(uv,r1,.05+.11*(1.-pud)); R=mirror;
    } else if(k==4){ float s=uTime*.55; vec2 q=w*.22; float fall=1./(1.+t*.02); vec3 n1=vec3(0.); float amp=uRoad.w; for(int i=0;i<4;i++){ float a=float(i)*1.9+.6; vec2 dr=vec2(cos(a),sin(a)); float fr=1.1*pow(1.75,float(i)); float ph=dot(q,dr)*fr*2.4+s*(1.3+.35*float(i))+vn(q*fr*.7+float(i)*5.)*3.; n1.xz+=dr*cos(ph)*amp*.10/float(i+1)*fall; } n1.xz+=(vec2(vn(w*3.1+s*1.7),vn(w*3.1-s*1.4+7.))-.5)*.12*amp*fall; N=normalize(vec3(n1.x,1.,n1.z));
      al=uGround.rgb; gloss=.97; F0=.03; refl=1.; vec2 uv=gl_FragCoord.xy*uSize.zw+N.xz*vec2(.55,.75); mirror=back(uv+vec2(0.,-.02-.05*amp*smoothstep(4.,60.,t)),1.2+min(t*.012,1.6),.03+.05*amp); float sl=vn(w*vec2(.35,.9)+s*.7)*.6+vn(w*vec2(1.3,2.9)-s)*.4; R=mirror*mix(vec3(.62,.74,.82),vec3(.95),sl); R+=uSunCol*smoothstep(.72,.9,sl)*pow(max(dot(normalize(vec3(d.x,0.,d.z)),normalize(vec3(uSun.x,0.,uSun.z))),0.),24.)*.45*smoothstep(.5,.0,uSun.y); float run=.9*sin(w.y*.21+uTime*.45)+.9*vn(vec2(w.y*.35,uTime*.25)), x0=w.x*uGround2.y-uGround2.x-run; float ed=(smoothstep(.55,.0,abs(x0-.1))+.55*smoothstep(.35,.0,abs(x0-2.2-.6*vn(vec2(w.y*.5,4.))))+.4*smoothstep(1.4,.0,x0)*step(0.,x0))*step(.5,abs(uGround2.y)); ed=clamp(ed,0.,1.)*smoothstep(.36,.66,vn(w*vec2(5.,3.2)+uTime*.15)*.6+vn(w*vec2(13.,9.))*.4); al=mix(al,vec3(.55,.57,.58),ed); refl*=1.-ed*.85;
    } else { float g=fb(w*.7), h=vn(w*13.); al*=.72+.5*g+.16*h; if(uGround2.z>0.){ al=mix(al,vec3(.72,.78,.86),smoothstep(.35,.75,N.y)*uGround2.z); if(h1(floor(w*60.))>.997) em+=uSunCol*.25*uGround2.z*max(0.,dot(N,uSun)); gloss=.12; } N=normalize(N+vec3(vn(w*3.)-.5,0.,vn(w*3.+5.)-.5)*.22+vec3(vn(w*17.)-.5,0.,vn(w*17.+3.)-.5)*.16); wrap=.12; }
  } else if(k==5||k==10){ wrap=.45; gloss=.12; glow=.65; if(k==10){ al*=mix(.18,1.25,vM.w); } }
  else if(k==6){ gloss=.12+vM.y*.35; wrap=.18; F0=.04; if(vM.y<.2){ float a=atan(vL.x,vL.z+.02); float low=smoothstep(1.25,.75,vL.y), body=smoothstep(1.46,1.36,vL.y); vec2 q=vec2(a*2.6,vL.y*1.6); float fo=vn(q*vec2(2.3,1.))+.5*vn(q*vec2(5.1,1.7)+3.); float fx=vn((q+vec2(.05,0.))*vec2(2.3,1.))+.5*vn((q+vec2(.05,0.))*vec2(5.1,1.7)+3.); vec3 tn=normalize(vec3(N.z,0.,-N.x)+1e-4); N=normalize(N+tn*(fo-fx)*2.1*(.25+low)*body); al*=mix(.95,.72+.32*fo,body); float seam=smoothstep(.012,.004,abs(vL.x))*step(0.,vL.z)*step(vL.y,1.44); al*=1.-.5*seam; } }
  else if(k==7){ gloss=.86; F0=.12; }
  else if(k==9){ gloss=.97; F0=.08; al*=.2; }
  else if(k==11){ em=uAcc.rgb*vM.y*8.*(.4+uBeat.y); al=vec3(.01); }
  else if(k==12){ // a shop's window, with depth behind the glass
    float s=floor(vM.z*255.+.5); vec3 tn=normalize(vec3(N.z,0.,-N.x)); vec2 u=vec2(dot(vW,tn),vW.y); vec3 q=vec3(dot(d,tn),d.y,max(-dot(d,N),.12)); vec3 wc=mix(vec3(1.,.64,.32),vec3(.66,.86,1.),step(.72,h1(s)));
    vec2 b=u+q.xy/q.z*2.6, m=u+q.xy/q.z*.9; float fl=smoothstep(.0,.35,b.y)*.85+.15, sh=smoothstep(.06,.10,abs(fract(b.y*.95)-.5)*1.05+.0)*.35+.65; float gd=.62+.38*smoothstep(.25,.75,vn(b*vec2(3.1,1.9)+s)); vec3 c0=wc*fl*sh*gd*(.55+.6*exp(-1.4*abs(b.y-2.6)));
    float per=2.4+h1(s+2.), ci=floor(m.x/per), cx=(fract(m.x/per)-.5)*per+(h1(ci+s)-.5)*.9; float who=step(.42,h1(ci+s*2.)); float man=smoothstep(.02,-.02,min(length(vec2(cx,m.y-1.72))-.12,max(abs(cx)-.24*smoothstep(.55,1.45,m.y)-.05,abs(m.y-1.0)-.58)))*who; c0*=1.-.82*man; float fr=smoothstep(.05,.03,abs(fract(u.x/1.9+h1(s))-.5)*1.9); em=c0*vM.y*2.1*(1.-.85*fr)*uAcc.x*smoothstep(3.35,3.1,u.y); al=vec3(.02); gloss=.9; F0=.06; }
  if(uCarry<.5&&N.y>.6) for(int i=0;i<4;i++){ vec3 q=vW-uFeet[i].xyz; float h=max(uFeet[i].w,0.); ao*=1.-.62*exp(-dot(q.xz,q.xz)*(26./(1.+h*30.)))*exp(-h*9.)*step(abs(q.y),.5); }
  // Light on it: the sun or moon, the sky all round, every lamp near.
  float sh=shade(vW,N); float nl=dot(N,uSun); float di=clamp((nl+wrap)/(1.+wrap),0.,1.);
  vec3 up=air(vec3(.0,1.,.0))*.5+air(normalize(vec3(N.x,.25,N.z)))*.6; vec3 dn=mix(uHor,uGround.rgb*(uSunCol*max(uSun.y,0.)*.4+uHor),.75)*.45; vec3 amb=mix(dn,up,N.y*.5+.5);
  if(k==4){ di=0.; }
  vec3 c=al*(uSunCol*di*sh*mix(ao,1.,k==3||k==8?.35:.8)+amb*ao);
  if(glow>0.) c+=al*uSunCol*pow(clamp(dot(d,uSun),0.,1.),3.)*glow*sh*1.4*max(ao,.35);
  vec3 H=normalize(uSun-d); float sp=pow(max(dot(N,H),0.),mix(8.,420.,gloss*gloss))*mix(.05,7.,gloss*gloss); float fr=F0+(1.-F0)*pow(1.-nv,5.);
  c+=uSunCol*sp*fr*sh*step(0.,nl+.1)*(k==4?1.6:1.);
  for(int i=0;i<${LIGHTS};i++){ if(uLp[i].w<=0.) continue; vec3 q=uLp[i].xyz-vW; float r2=dot(q,q); q/=sqrt(r2); float at=1./(1.+r2*.55)*smoothstep(1.,.3,sqrt(r2)/uLp[i].w); float a=clamp((dot(N,q)+wrap)/(1.+wrap),0.,1.); vec3 h=normalize(q-d); c+=uLc[i].rgb*at*(al*a*4.8*mix(1.,ao,.5)+pow(max(dot(N,h),0.),mix(8.,260.,gloss*gloss))*fr*mix(.4,16.,gloss*gloss)); }
  if(refl>0.) c=mix(c,R,clamp(fr*(k==4?1.:1.9)+(k==3?.10:.0),0.,.93)*refl);
  else { vec3 r=reflect(d,N); if(k==1&&r.y<.05) r.y=.05; vec3 sr=(gloss>.6?sky(normalize(vec3(r.x,max(r.y,.01),r.z))):air(r)); c+=sr*fr*gloss*mix(ao,1.,.3)*(k==6?1.5:1.); }
  if(k==6) c+=uSunCol*pow(1.-nv,3.)*clamp(dot(d,uSun)+.25,0.,1.)*sh*.22*(al+.05);
  c+=em; vec4 f=mist(d,t); c=c*f.a+f.rgb;
  if(!(c.r+c.g+c.b<1e5)) c=vec3(0.); o=vec4(clamp(c,0.,60.),carry);
}`;

  const SKYV = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D; precision highp sampler2DShadow; const vec2 P[3]=vec2[3](vec2(-1,-1),vec2(3,-1),vec2(-1,3)); out vec2 vU; void main(){ vU=P[gl_VertexID]*.5+.5; gl_Position=vec4(P[gl_VertexID],1.,1.); }`;
  const SKYF = COMMON + `in vec2 vU; uniform mat4 uIVP; layout(location=0) out vec4 o; void main(){ vec4 q=uIVP*vec4(vU*2.-1.,1.,1.); vec3 d=normalize(q.xyz/q.w-uEye); vec3 c=sky(d); vec4 f=mist(d,900.); float cover=1.-f.a; c=mix(c,air(d),clamp(cover,0.,1.)*.75)+f.rgb*0.; vec3 h=vec3(0.); for(int i=0;i<${LIGHTS};i++){ if(uLp[i].w<=0.) continue; vec3 p=uLp[i].xyz-uEye; float e=dot(p,d); float r=sqrt(max(dot(p,p)-e*e,.02)); h+=uLc[i].rgb*((1.5708-atan(-e/r))/r)*uLc[i].w*exp(-uAir.x*max(e,0.)*.6)*.022; } o=vec4(min(c+h,vec3(60.)),0.); }`;

  // Rain, snow, dust, embers, fireflies, leaves: small cards in a box
  // that goes with the camera. Beams of light are cones, soft edged.
  const PV = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D; precision highp sampler2DShadow; layout(location=0) in vec3 aP; layout(location=4) in vec4 aI; uniform mat4 uVP; uniform vec3 uEye,uRight,uUp,uAhead; uniform float uTime; uniform vec4 uKind; uniform vec4 uBox; uniform vec4 uWind; uniform vec4 uBeat; uniform float uThin; out vec2 vU; out float vA; out vec3 vW; out float vR;
void main(){ vec3 c=aI.xyz; float r=aI.w; vec3 v=vec3(uWind.x,-1.,uWind.y)*uKind.y; if(uKind.x>2.5) v=vec3(uWind.x*.4,uKind.y*(.6+r*.8),uWind.y*.4); vec3 p=c*uBox.xyz+v*uTime*(.8+.4*r); if(uKind.x>1.5) p+=vec3(sin(uTime*(.5+r)+r*40.),sin(uTime*(.4+r*.6)+r*70.)*.6,cos(uTime*(.6+r*.7)+r*20.))*uKind.w; vec3 o=uEye+uAhead*uBox.z*.42; o.y=max(o.y,uBox.y*.36); p=mod(p-o+uBox.xyz*.5,uBox.xyz)-uBox.xyz*.5+o; vec2 q=aP.xy; vU=q*2.; vR=r; vA=1.; vec3 a=uRight,b=uUp; float s=uKind.z*(.6+.8*r); vec3 w=p; if(uKind.x<1.5){ vec3 dir=normalize(v); float far=distance(p,uEye), wide=max(s*.10,far*uThin); vA=min(1.,s*.10/wide*1.6); w+=a*q.x*wide+dir*q.y*s*(9.+9.*r); } else w+=(a*q.x+b*q.y)*s; if(uKind.x>3.5) vA=pow(.5+.5*sin(uTime*(1.+r*2.)+r*50.),3.)*(.5+uBeat.z); vW=w; gl_Position=uVP*vec4(w,1.); }`;
  const PF = COMMON + `in vec2 vU; in float vA; in vec3 vW; in float vR; uniform vec4 uKind; uniform vec4 uDot; uniform sampler2D uDepth; uniform vec4 uSize; uniform vec2 uNF; layout(location=0) out vec4 o;
void main(){ float z=texture(uDepth,gl_FragCoord.xy*uSize.zw).r; float ld=uNF.x*uNF.y/(uNF.y-z*(uNF.y-uNF.x)); vec3 e=vW-uEye; float t=length(e); vec3 d=e/t; float mine=uNF.x*uNF.y/(uNF.y-gl_FragCoord.z*(uNF.y-uNF.x)); float soft=clamp((ld-mine)*2.,0.,1.); float m; if(uKind.x<1.5) m=(1.-abs(vU.x))*(1.-vU.y*vU.y); else m=smoothstep(1.,.1,length(vU)); vec3 l=(air(vec3(d.x,.2,d.z))*.8+uSunCol*.10*(.3+2.5*pow(max(dot(d,uSun),0.),6.)))*uDot.a; for(int i=0;i<${LIGHTS};i++){ if(uLp[i].w<=0.) continue; vec3 q=uLp[i].xyz-vW; l+=uLc[i].rgb*3.2/(1.+dot(q,q)*.5)*uDot.a; } l=l*uDot.rgb+(uKind.x>3.5?uDot.rgb*5.:vec3(0.)); float a=m*vA*soft*smoothstep(.25,1.1,t); o=vec4(l*a,uKind.x>1.5&&uKind.x<2.5?a*.55:a*.12); }`;
  const BV = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D; precision highp sampler2DShadow; layout(location=0) in vec3 aP; layout(location=1) in vec3 aN; uniform mat4 uVP,uModel; out vec3 vW,vN,vO; void main(){ vec4 p=uModel*vec4(aP,1.); vW=p.xyz; vN=mat3(uModel)*aN; vO=aP; gl_Position=uVP*p; }`;
  const BF = COMMON + `in vec3 vW,vN,vO; uniform vec4 uRay; uniform float uSoft; layout(location=0) out vec4 o; void main(){ vec3 d=normalize(vW-uEye); float e=abs(dot(normalize(vN),d)); float l=clamp(vO.y,0.,1.); float a=pow(e,1.7)*pow(1.-l,1.25)*smoothstep(0.,.03,l); a*=.6+.55*fb(vW.xz*.5+vec2(vW.y*.4-uTime*.3,uTime*.13)); a*=smoothstep(1.,9.,distance(vW,uEye)); o=vec4(uRay.rgb*uRay.a*a*uSoft,0.); }`;

  const DEPTHF = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D; precision highp sampler2DShadow; in vec4 vM; void main(){ if(vM.x==2.||vM.x==4.) discard; }`;

  // After the picture: motion blur, focus, glow, light shafts, then the
  // film stock: colour, grain, the wide frame and its lettering.
  const RND = `float rnd(vec2 p){ uvec2 v=uvec2(ivec2(p))*1664525u+1013904223u; v.x+=v.y*1664525u; v.y+=v.x*1664525u; v^=v>>16u; v.x+=v.y*1664525u; v.y+=v.x*1664525u; v^=v>>16u; return float(v.x>>8)*(1./16777216.); }
`;
  const Q = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D; precision highp sampler2DShadow; in vec2 vU; layout(location=0) out vec4 o; `;
  const LENS = Q + RND + `uniform sampler2D uC,uDepth; uniform mat4 uIVP,uPVP; uniform vec4 uSize; uniform vec2 uNF; uniform vec4 uFocus; uniform float uShut; uniform float uSeed;

float lin(float z){ return uNF.x*uNF.y/(uNF.y-z*(uNF.y-uNF.x)); }
float coc(float z){ float d=lin(z); return clamp((1./uFocus.x-1./d)*uFocus.y,-1.,1.)*uFocus.z; }
void main(){ float z=texture(uDepth,vU).r; vec4 c0=texture(uC,vU); float j=rnd(gl_FragCoord.xy); vec2 v=vec2(0.);
  if(uShut>0.&&c0.a<.5){ vec4 p=uIVP*vec4(vU*2.-1.,z*2.-1.,1.); p/=p.w; vec4 q=uPVP*p; v=(vU-(q.xy/q.w*.5+.5))*uShut; float l=length(v*uSize.xy); if(l>uSize.y*.055) v*=uSize.y*.055/l; if(l<.6) v=vec2(0.); }
  float r0=coc(z); vec3 s=c0.rgb; float w=1.; float asp=uSize.y/uSize.x; float big=max(abs(r0),uFocus.z*.35*step(.001,uFocus.z));
  if(big*uSize.y>.7||v!=vec2(0.)){ for(int i=1;i<22;i++){ float f=(float(i)+j)/22.; float a=float(i)*2.39996+j*6.283; vec2 k=vec2(cos(a)*asp,sin(a))*sqrt(f)*big; vec2 u=vU+k+v*(fract(f*5.+j)-.5); u=clamp(u,.001,.999); float zi=texture(uDepth,u).r; vec4 ci=texture(uC,u); float ri=abs(coc(zi)); float dz=lin(zi)-lin(z); float g=dz>.0?smoothstep(0.,1.,abs(r0)/(length(k*vec2(1./asp,1.))+1e-5)):smoothstep(0.,1.,ri/(length(k*vec2(1./asp,1.))+1e-5)); g=max(g,length(v)>0.&&ci.a<.5?.9*step(big*uSize.y,2.):0.); if(ci.a>.5&&v!=vec2(0.)&&c0.a<.5) g*=.12; vec3 cc=min(ci.rgb,vec3(24.)); g*=1.+min(dot(cc,vec3(.33)),6.)*.35*step(1.,big*uSize.y); s+=cc*g; w+=g; } }
  o=vec4(s/w,1.); }`;
  const DOWN = Q + `uniform sampler2D uC; uniform vec4 uSize; uniform float uFirst; void main(){ vec2 e=uSize.zw; vec3 s=vec3(0.); for(int y=-1;y<=1;y++) for(int x=-1;x<=1;x++){ vec3 c=texture(uC,vU+vec2(x,y)*e).rgb; float w=(x==0?2.:1.)*(y==0?2.:1.); if(uFirst>0.){ float l=max(c.r,max(c.g,c.b)); c*=smoothstep(.6,2.6,l)*.95+.05; c=min(c,vec3(18.)); } s+=c*w; } o=vec4(s/16.,1.); }`;
  const UP = Q + `uniform sampler2D uC,uB; uniform vec4 uSize; uniform float uK; void main(){ vec2 e=uSize.zw; vec3 s=texture(uC,vU).rgb*4.; s+=(texture(uC,vU+vec2(e.x,0.)).rgb+texture(uC,vU-vec2(e.x,0.)).rgb+texture(uC,vU+vec2(0.,e.y)).rgb+texture(uC,vU-vec2(0.,e.y)).rgb)*2.; s+=texture(uC,vU+e).rgb+texture(uC,vU-e).rgb+texture(uC,vU+vec2(e.x,-e.y)).rgb+texture(uC,vU+vec2(-e.x,e.y)).rgb; o=vec4(texture(uB,vU).rgb+s/16.*uK,1.); }`;
  // What shines in the open sky, small and soft, then drawn out from the sun:
  // a leaf across the sun dims it and never shows as a shape of its own.
  const OPEN = Q + `uniform sampler2D uC,uDepth; uniform vec4 uSize; vec3 at(vec2 k){ vec2 q=vU+k*uSize.zw; vec3 c=min(textureLod(uC,q,0.).rgb,vec3(7.)); return c*(smoothstep(.75,2.6,max(c.r,max(c.g,c.b)))*smoothstep(.99985,1.,textureLod(uDepth,q,0.).r)); } void main(){ vec3 s=vec3(0.); for(int i=0;i<16;i++) s+=at(vec2(float(i&3),float(i>>2))*2.6-3.9); o=vec4(s/16.,1.); }`;
  const RAYS = Q + RND + `uniform sampler2D uC; uniform vec3 uAt; uniform vec4 uSize; void main(){ vec2 way=uAt.xy-vU, wide=vec2(uSize.x/uSize.y,1.); float j=.35+.3*rnd(gl_FragCoord.xy+17.); vec3 s=vec3(0.); for(int i=0;i<44;i++){ float f=(float(i)+j)/44.; vec2 q=clamp(vU+way*f,.002,.998), g=(q-uAt.xy)*wide; s+=textureLod(uC,q,0.).rgb*(1.-.6*f)*exp(-dot(g,g)*2.4); } o=vec4(s/44.*uAt.z*.62,1.); }`;
  const LAST = Q + RND + `uniform sampler2D uC,uBloom,uRays,uType,uOther; uniform vec4 uSize; uniform vec4 uGrade; uniform vec3 uLift,uGain; uniform vec4 uFade; uniform vec4 uFilm; uniform float uSeed; uniform vec2 uKick2; uniform vec3 uFlash;

vec3 tone(vec3 x){ x=max(x,0.); vec3 a=x*(x*2.51+.03), b=x*(x*2.43+.59)+.14; return clamp(a/b,0.,1.); }
void main(){ vec2 u=vU; u=(u-.5)*(1.-uKick2.x*.012)+.5; vec2 k=(u-.5); float r2=dot(k,k); vec2 ca=k*r2*.0045*uFilm.y; vec3 c; c.r=texture(uC,u+ca).r; c.g=texture(uC,u).g; c.b=texture(uC,u-ca).b;
  vec3 b=texture(uBloom,u).rgb; c=mix(c,b,.045*uFilm.z)+b*vec3(.060,.040,.034)*uFilm.z; c+=texture(uRays,u).rgb; c+=uFlash;
  c*=uGrade.x; float pk=max(c.r,max(c.g,c.b)); c=mix(c,vec3(pk)*vec3(1.,.94,.86),smoothstep(.9,7.,pk)*.42); float vig=1.-r2*vec2(1.1,.0).x*uFilm.w; c*=vig; float l=dot(c,vec3(.2126,.7152,.0722)); c=max(mix(vec3(l),c,uGrade.y),0.);
  c=tone(c*.82); c=pow(c,vec3(1./2.2)); c=mix(c,c*c*(3.-2.*c),uGrade.z); float m=dot(c,vec3(.3,.6,.1)); c+=uLift*(1.-m)*(1.-m); c*=mix(vec3(1.),uGain,smoothstep(.15,.95,m));
  vec2 gp=gl_FragCoord.xy+floor(uSeed*7919.); float g=rnd(gp)+rnd(gp+vec2(311.,97.))-1.; float g2=mix(rnd(floor(gp*.5)),rnd(floor(gp*.5)+vec2(1.,0.)),.5)-.5; c+=(g*.6+g2*.7)*uFilm.x*(.35+.9*m*(1.-m)*2.);
  c=mix(c,texture(uOther,vU).rgb,uFade.y); vec4 ty=texture(uType,vU); c=mix(c,ty.rgb/max(ty.a,1e-3),ty.a*uFade.z); c*=uFade.x; o=vec4(c,1.); }`;
  const COPY = Q + `uniform sampler2D uC; void main(){ o=texture(uC,vU); }`;

  function build(gl, vs, fs, name) {
    const p = gl.createProgram();
    for (const [t, s] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const h = gl.createShader(t); gl.shaderSource(h, s); gl.compileShader(h);
      if (!gl.getShaderParameter(h, gl.COMPILE_STATUS) && !gl.isContextLost()) throw new Error(`${name}: ${gl.getShaderInfoLog(h)}`);
      gl.attachShader(p, h);
    }
    gl.linkProgram(p); if (!gl.getProgramParameter(p, gl.LINK_STATUS) && !gl.isContextLost()) throw new Error(`${name}: ${gl.getProgramInfoLog(p)}`);
    const known = {}; return { p, u: (n) => (n in known ? known[n] : (known[n] = gl.getUniformLocation(p, n))) };
  }

  class Engine {
    constructor(gl) {
      this.gl = gl; this.float = !!(gl.getExtension("EXT_color_buffer_float") || gl.getExtension("EXT_color_buffer_half_float")); gl.getExtension("OES_texture_float_linear");
      this.pMain = build(gl, VS, FS, "surfaces"); this.pDepth = build(gl, VS, DEPTHF, "shadows"); this.pSky = build(gl, SKYV, SKYF, "sky"); this.pDust = build(gl, PV, PF, "weather"); this.pBeam = build(gl, BV, BF, "beams");
      for (const [k, f] of Object.entries({ lens: LENS, down: DOWN, up: UP, open: OPEN, rays: RAYS, last: LAST, copy: COPY })) this[k] = build(gl, SKYV, f, k);
      this.empty = gl.createVertexArray(); this.w = 0; this.h = 0; this.meshes = new Map(); this.samples = Math.min(4, gl.getParameter(gl.MAX_SAMPLES) || 0);
      const T = (this.shadow = gl.createTexture()); gl.bindTexture(gl.TEXTURE_2D, T); gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT24, 2048, 2048, 0, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT, null);
      for (const [a, b] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE], [gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL]]) gl.texParameteri(gl.TEXTURE_2D, a, b);
      this.shadowFb = gl.createFramebuffer(); gl.bindFramebuffer(gl.FRAMEBUFFER, this.shadowFb); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, T, 0);
      this.type = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, this.type); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4)); this.smoothTexture();
      this.black = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, this.black); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4)); this.smoothTexture();
      this.card = this.mesh(this.cardShape()); this.cone = this.mesh(this.coneShape());
    }
    cardShape() { const g = new F.Geo(8); g.quad([-0.5, -0.5, 0], [0.5, -0.5, 0], [0.5, 0.5, 0], [-0.5, 0.5, 0]); return g.done(); }
    coneShape() { const g = new F.Geo(256); for (let i = 0; i <= 40; i++) { const a = i / 40 * F.TAU, c = Math.cos(a), s = Math.sin(a); g.v(c * 0.02, 0, s * 0.02, c, 0, s); g.v(c, 1, s, c, 0, s); } for (let i = 0; i < 40; i++) { const o = i * 2; g.tri(o, o + 2, o + 3); g.tri(o, o + 3, o + 1); } return g.done(); }
    smoothTexture(mip) { const gl = this.gl; for (const [a, b] of [[gl.TEXTURE_MIN_FILTER, mip ? gl.LINEAR_MIPMAP_LINEAR : gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, a, b); }
    target(w, h, { depth = false, mip = false, plain = false } = {}) {
      const gl = this.gl, t = { w, h, tex: gl.createTexture(), fb: gl.createFramebuffer() };
      gl.bindTexture(gl.TEXTURE_2D, t.tex);
      if (this.float && !plain) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, w, h, 0, gl.RGBA, gl.HALF_FLOAT, null); else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      if (mip) gl.generateMipmap(gl.TEXTURE_2D); this.smoothTexture(mip); gl.bindFramebuffer(gl.FRAMEBUFFER, t.fb); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t.tex, 0);
      if (depth) { t.depth = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, t.depth); gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT24, w, h, 0, gl.DEPTH_COMPONENT, gl.UNSIGNED_INT, null); for (const [a, b] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, a, b); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, t.depth, 0); }
      return t;
    }
    drop(t) { const gl = this.gl; if (!t) return; if (t.tex) gl.deleteTexture(t.tex); if (t.depth) gl.deleteTexture(t.depth); if (t.rc) gl.deleteRenderbuffer(t.rc); if (t.rd) gl.deleteRenderbuffer(t.rd); gl.deleteFramebuffer(t.fb); }
    size(w, h) {
      w = Math.max(64, Math.round(w / 2) * 2); h = Math.max(36, Math.round(h / 2) * 2); if (w === this.w && h === this.h) return;
      const gl = this.gl; for (const t of [this.scene, this.many, this.mirror, this.lensed, this.held, this.shafts, this.shine, ...(this.steps || []), ...(this.backs || [])]) this.drop(t);
      this.w = w; this.h = h; this.scene = this.target(w, h, { depth: true }); this.lensed = this.target(w, h); this.held = this.target(w, h, { plain: true }); this.mirror = this.target(w >> 1, h >> 1, { depth: true, mip: true }); this.shafts = this.target(w >> 2, h >> 2); this.shine = this.target(w >> 2, h >> 2);
      this.many = null;
      if (this.samples > 1) {
        const m = this.many = { fb: gl.createFramebuffer(), rc: gl.createRenderbuffer(), rd: gl.createRenderbuffer() }; gl.bindFramebuffer(gl.FRAMEBUFFER, m.fb);
        gl.bindRenderbuffer(gl.RENDERBUFFER, m.rc); gl.renderbufferStorageMultisample(gl.RENDERBUFFER, this.samples, this.float ? gl.RGBA16F : gl.RGBA8, w, h); gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, m.rc);
        gl.bindRenderbuffer(gl.RENDERBUFFER, m.rd); gl.renderbufferStorageMultisample(gl.RENDERBUFFER, this.samples, gl.DEPTH_COMPONENT24, w, h); gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, m.rd);
        if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) { this.drop(m); this.many = null; this.samples = 0; }
      }
      this.steps = []; this.backs = []; for (let i = 0, a = w >> 1, b = h >> 1; i < 6 && b > 6; i++, a >>= 1, b >>= 1) { this.steps.push(this.target(a, b)); this.backs.push(this.target(a, b)); }
    }
    // Shapes to the graphics chip, and off it again when a place is left.
    mesh(g, spots) {
      const gl = this.gl, m = { vao: gl.createVertexArray(), vb: gl.createBuffer(), ib: gl.createBuffer(), count: g.count, many: 0 };
      gl.bindVertexArray(m.vao); gl.bindBuffer(gl.ARRAY_BUFFER, m.vb); gl.bufferData(gl.ARRAY_BUFFER, g.data, gl.STATIC_DRAW); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, m.ib); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, g.index, gl.STATIC_DRAW);
      const at = (i, n, t, norm, stride, off) => { gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, n, t, norm, stride, off); };
      if (g.points) { at(0, 3, gl.FLOAT, false, 56, 0); at(1, 3, gl.FLOAT, false, 56, 12); at(2, 3, gl.FLOAT, false, 56, 24); at(3, 1, gl.FLOAT, false, 56, 36); at(6, 4, gl.FLOAT, false, 56, 40); }
      else { at(0, 3, gl.FLOAT, false, 24, 0); at(1, 3, gl.BYTE, true, 24, 12); at(2, 3, gl.UNSIGNED_BYTE, true, 24, 16); at(3, 4, gl.UNSIGNED_BYTE, true, 24, 20); }
      if (spots) { m.sb = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, m.sb); gl.bufferData(gl.ARRAY_BUFFER, spots, gl.STATIC_DRAW); at(4, 4, gl.FLOAT, false, 32, 0); at(5, 4, gl.FLOAT, false, 32, 16); gl.vertexAttribDivisor(4, 1); gl.vertexAttribDivisor(5, 1); m.many = spots.length / 8; }
      gl.bindVertexArray(null); return m;
    }
    free(m) { const gl = this.gl; if (!m) return; gl.deleteVertexArray(m.vao); gl.deleteBuffer(m.vb); gl.deleteBuffer(m.ib); if (m.sb) gl.deleteBuffer(m.sb); }
    // The lettering, drawn elsewhere on an ordinary canvas.
    words(canvas) { const gl = this.gl; gl.bindTexture(gl.TEXTURE_2D, this.type); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, canvas); gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false); }
    into(t, w, h) { const gl = this.gl; gl.bindFramebuffer(gl.FRAMEBUFFER, t ? t.fb : null); gl.viewport(0, 0, w || t.w, h || t.h); }
    bind(p, unit, name, tex) { const gl = this.gl; gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, tex); gl.uniform1i(p.u(name), unit); }
    full() { const gl = this.gl; gl.bindVertexArray(this.empty); gl.drawArrays(gl.TRIANGLES, 0, 3); }

    weather(p, s, eye) { // what every shader that looks at the world is told
      const gl = this.gl, L = s.look, u = p.u;
      gl.uniform3f(u("uEye"), ...eye); gl.uniform3f(u("uSun"), ...L.sun); gl.uniform3f(u("uSunCol"), ...L.sunCol); gl.uniform3f(u("uZen"), ...L.zen); gl.uniform3f(u("uHor"), ...L.hor); gl.uniform3f(u("uGlow"), ...L.glow);
      gl.uniform4f(u("uAir"), L.mist, L.fall, L.floor || 0, L.air === undefined ? 1 : L.air); gl.uniform4f(u("uSky"), L.grad || 4, L.stars || 0, L.clouds || 0, L.aurora || 0); gl.uniform4f(u("uWet"), s.wet || 0, s.rain || 0, 0, L.disc || 0.9996);
      gl.uniform4f(u("uBeat"), s.beats || 0, s.kick || 0, s.snare || 0, s.energy || 0); gl.uniform1f(u("uTime"), s.time); gl.uniform4f(u("uAcc"), (s.accent || [1, 0.3, 0.1])[0], (s.accent || [1, 0.3, 0.1])[1], (s.accent || [1, 0.3, 0.1])[2], s.blink || 0);
      const a = new Float32Array(LIGHTS * 4), b = new Float32Array(LIGHTS * 4); s.lamps.forEach((l, i) => { a.set([l.p[0], l.p[1], l.p[2], l.r || 20], i * 4); b.set([l.c[0], l.c[1], l.c[2], l.halo === undefined ? 1 : l.halo], i * 4); });
      gl.uniform4fv(u("uLp"), a); gl.uniform4fv(u("uLc"), b);
    }
    shapes(p, s, VP, pass) {
      const gl = this.gl, u = p.u, W = s.wind || [0.2, 0.1, 0.2];
      gl.uniformMatrix4fv(u("uVP"), false, VP); gl.uniform1f(u("uTime"), s.time); gl.uniform4f(u("uWind"), W[0], W[1], W[2], 0); gl.uniform4f(u("uBeat"), s.beats || 0, s.kick || 0, s.snare || 0, s.energy || 0);
      gl.uniform1i(u("uMode"), 0); gl.uniform1f(u("uCarry"), 0); gl.uniform3f(u("uTint"), 1, 1, 1); gl.uniformMatrix4fv(u("uModel"), false, M.id());
      for (const m of s.meshes) { if (pass === "shadow" && m.flat || pass === "mirror" && m.under) continue; gl.bindVertexArray(m.vao); if (m.many) { gl.uniform1i(u("uMode"), 2); gl.drawElementsInstanced(gl.TRIANGLES, m.count, gl.UNSIGNED_INT, 0, m.many); gl.uniform1i(u("uMode"), 0); } else gl.drawElements(gl.TRIANGLES, m.count, gl.UNSIGNED_INT, 0); }
      for (const t of s.things) { gl.uniformMatrix4fv(u("uModel"), false, t.matrix); gl.uniform1f(u("uCarry"), t.carry ? 1 : 0); gl.uniform3f(u("uTint"), ...(t.tint || [1, 1, 1])); gl.bindVertexArray(t.mesh.vao); gl.drawElements(gl.TRIANGLES, t.mesh.count, gl.UNSIGNED_INT, 0); }
      gl.uniform1i(u("uMode"), 1); gl.uniform3f(u("uTint"), 1, 1, 1);
      for (const q of s.people) { gl.uniform1f(u("uCarry"), q.carry ? 1 : 0); gl.uniformMatrix4fv(u("uBone[0]"), false, q.bones); gl.bindVertexArray(q.mesh.vao); gl.drawElements(gl.TRIANGLES, q.mesh.count, gl.UNSIGNED_INT, 0); }
    }
    surfaces(s, eye, VP, SVP, pass, w, h) {
      const gl = this.gl, p = this.pMain; gl.useProgram(p.p); this.weather(p, s, eye); gl.uniformMatrix4fv(p.u("uSVP"), false, SVP); this.bind(p, 0, "uShadow", this.shadow); this.bind(p, 1, "uMirror", pass === "mirror" ? this.black : this.mirror.tex);
      gl.uniform4f(p.u("uSize"), w, h, 1 / w, 1 / h); const r = s.road || [6, 0, 0, 1]; gl.uniform4f(p.u("uRoad"), ...r); gl.uniform4f(p.u("uGround"), ...(s.ground || [0.05, 0.05, 0.055]), 0); gl.uniform3f(p.u("uGround2"), ...(s.shore || [0, 0]), s.snow || 0); { const ft = new Float32Array(16).fill(-99); s.people.slice(0, 2).forEach((q, i) => ["footL", "footR"].forEach((n, j) => { const a = q.bones.joints[n]; ft.set([a[0], a[1] - 0.085, a[2] + 0.05, 0], (i * 2 + j) * 4); })); const flo = s.people.map((q) => Math.min(q.bones.joints.footL[1], q.bones.joints.footR[1]) - 0.085); s.people.slice(0, 2).forEach((q, i) => ["footL", "footR"].forEach((n, j) => { const o = (i * 2 + j) * 4; ft[o + 3] = ft[o + 1] - flo[i]; ft[o + 1] = flo[i]; })); gl.uniform4fv(p.u("uFeet[0]"), ft); }
      gl.uniform1f(p.u("uClip"), pass === "mirror" ? (s.level || 0) + 0.02 : 0);
      this.shapes(p, s, VP, pass);
      const k = this.pSky; gl.useProgram(k.p); this.weather(k, s, eye); gl.uniformMatrix4fv(k.u("uIVP"), false, M.inv(VP)); gl.depthFunc(gl.LEQUAL); this.full(); gl.depthFunc(gl.LESS);
    }
    // One frame. S is the whole shot at this moment; OUT null is the page.
    draw(s, { hold = false, other = 0 } = {}) {
      const gl = this.gl, { w, h } = this, C = s.camera, near = 0.08, far = 1400, asp = w / h;
      const P = M.persp(C.fov, asp, near, far), W = M.look(C.eye, C.at, C.up || [0, 1, 0]), VP = M.mul(P, W);
      gl.enable(gl.DEPTH_TEST); gl.depthMask(true); gl.disable(gl.BLEND); gl.disable(gl.CULL_FACE); gl.depthFunc(gl.LESS);
      // The sun's shadows, round where the camera looks.
      const reach = s.reach || 46, ahead = V.norm(V.sub(C.at, C.eye)); let mid = V.add(C.eye, V.mul(ahead, reach * 0.42)); const cellSize = reach / 1024 * 8; mid = mid.map((v) => Math.round(v / cellSize) * cellSize);
      const sunUp = Math.abs(s.look.sun[1]) > 0.95 ? [0, 0, 1] : [0, 1, 0], SVP = M.mul(M.ortho(reach * 2, reach * 2, -160, 260), M.look(V.add(mid, V.mul(s.look.sun, 100)), mid, sunUp));
      gl.bindFramebuffer(gl.FRAMEBUFFER, this.shadowFb); gl.viewport(0, 0, 2048, 2048); gl.clear(gl.DEPTH_BUFFER_BIT); if (!s.unlit) { gl.useProgram(this.pDepth.p); gl.enable(gl.POLYGON_OFFSET_FILL); gl.polygonOffset(1.5, 3); this.shapes(this.pDepth, s, SVP, "shadow"); gl.disable(gl.POLYGON_OFFSET_FILL); }
      // What wet ground and water give back.
      if (s.wet > 0 || s.water) { const y = s.level || 0, FL = [1, 0, 0, 0, 0, -1, 0, 0, 0, 0, 1, 0, 0, 2 * y, 0, 1], RVP = M.mul(VP, FL); this.into(this.mirror); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); this.reflecting = true; this.surfaces(s, [C.eye[0], 2 * y - C.eye[1], C.eye[2]], RVP, SVP, "mirror", this.mirror.w, this.mirror.h); this.beams(s, [C.eye[0], 2 * y - C.eye[1], C.eye[2]], RVP); gl.bindTexture(gl.TEXTURE_2D, this.mirror.tex); gl.generateMipmap(gl.TEXTURE_2D); }
      const first = this.many || this.scene; gl.bindFramebuffer(gl.FRAMEBUFFER, first.fb); gl.viewport(0, 0, w, h); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT); this.surfaces(s, C.eye, VP, SVP, "", w, h);
      if (this.many) { gl.bindFramebuffer(gl.READ_FRAMEBUFFER, this.many.fb); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.scene.fb); gl.blitFramebuffer(0, 0, w, h, 0, 0, w, h, gl.COLOR_BUFFER_BIT, gl.NEAREST); gl.blitFramebuffer(0, 0, w, h, 0, 0, w, h, gl.DEPTH_BUFFER_BIT, gl.NEAREST); }
      gl.disable(gl.DEPTH_TEST);
      // Motion blur and focus, then the weather over them.
      const C0 = s.before || C, PW = M.mul(M.persp(C0.fov, asp, near, far), M.look(C0.eye, C0.at, C0.up || [0, 1, 0])), IVP = M.inv(VP), seed = (s.time * 24 | 0) % 997 * 0.137;
      this.into(this.lensed); gl.disable(gl.BLEND); const l = this.lens; gl.useProgram(l.p); this.bind(l, 0, "uC", this.scene.tex); this.bind(l, 1, "uDepth", this.scene.depth); gl.uniformMatrix4fv(l.u("uIVP"), false, IVP); gl.uniformMatrix4fv(l.u("uPVP"), false, PW); gl.uniform4f(l.u("uSize"), w, h, 1 / w, 1 / h); gl.uniform2f(l.u("uNF"), near, far); gl.uniform4f(l.u("uFocus"), C.focus || 8, (C.open || 0) * 6, (C.open || 0) * 0.021, 0); gl.uniform1f(l.u("uShut"), s.before ? 1 : 0); gl.uniform1f(l.u("uSeed"), seed); this.full();
      gl.enable(gl.BLEND); this.beams(s, C.eye, VP, w, h); this.dust(s, C, VP, W, near, far); gl.disable(gl.BLEND);
      // Glow, and shafts of light when the sun is in front.
      let from = this.lensed; const d = this.down; gl.useProgram(d.p); this.steps.forEach((t, i) => { this.into(t); this.bind(d, 0, "uC", from.tex); gl.uniform4f(d.u("uSize"), from.w, from.h, 1 / from.w, 1 / from.h); gl.uniform1f(d.u("uFirst"), i ? 0 : 1); this.full(); from = t; });
      const up = this.up; gl.useProgram(up.p); for (let i = this.steps.length - 2; i >= 0; i--) { const t = this.backs[i]; this.into(t); this.bind(up, 0, "uC", from.tex); this.bind(up, 1, "uB", this.steps[i].tex); gl.uniform4f(up.u("uSize"), from.w, from.h, 1 / from.w, 1 / from.h); gl.uniform1f(up.u("uK"), 1.05); this.full(); from = t; }
      const f = V.dot(ahead, s.look.sun), q = M.mul(VP, M.move(...V.add(C.eye, V.mul(s.look.sun, 500)))), sx = q[12] / q[15] * 0.5 + 0.5, sy = q[13] / q[15] * 0.5 + 0.5, power = (s.look.shafts || 0) * F.smooth(0.2, 0.75, f);
      if (power > 0.01) { const r = this.open; this.into(this.shine); gl.useProgram(r.p); this.bind(r, 0, "uC", this.scene.tex); this.bind(r, 1, "uDepth", this.scene.depth); gl.uniform4f(r.u("uSize"), w, h, 1 / w, 1 / h); this.full(); }
      this.into(this.shafts); gl.clear(gl.COLOR_BUFFER_BIT); if (power > 0.01) { const r = this.rays; gl.useProgram(r.p); this.bind(r, 0, "uC", this.shine.tex); gl.uniform3f(r.u("uAt"), sx, sy, power); gl.uniform4f(r.u("uSize"), w, h, 1 / w, 1 / h); this.full(); }
      // The film stock, to the page or held for a dissolve.
      const z = this.last, G = s.look.grade || {}; if (hold) this.into(this.held); else { gl.bindFramebuffer(gl.FRAMEBUFFER, null); const cw = gl.drawingBufferWidth, ch = gl.drawingBufferHeight, fh = Math.min(ch, Math.round(cw / asp)), fw = Math.min(cw, Math.round(ch * asp)); gl.viewport(0, 0, cw, ch); gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); gl.clearColor(0, 0, 0, 0); gl.viewport((cw - fw) >> 1, (ch - fh) >> 1, fw, fh); }
      gl.useProgram(z.p); this.bind(z, 0, "uC", this.lensed.tex); this.bind(z, 1, "uBloom", from.tex); this.bind(z, 2, "uRays", this.shafts.tex); this.bind(z, 3, "uType", this.type); this.bind(z, 4, "uOther", hold ? this.black : this.held.tex);
      gl.uniform4f(z.u("uSize"), w, h, 1 / w, 1 / h); gl.uniform4f(z.u("uGrade"), (s.look.expose || 1) * (s.expose || 1), G.colour === undefined ? 1 : G.colour, G.contrast === undefined ? 0.35 : G.contrast, 0); gl.uniform3f(z.u("uLift"), ...(G.lift || [0, 0, 0])); gl.uniform3f(z.u("uGain"), ...(G.gain || [1, 1, 1]));
      gl.uniform4f(z.u("uFade"), hold ? 1 : (s.fade === undefined ? 1 : s.fade), hold ? 0 : other, hold ? 0 : (s.type || 0), 0); gl.uniform4f(z.u("uFilm"), (G.grain === undefined ? 0.055 : G.grain) * 0.45, 1, G.bloom === undefined ? 1 : G.bloom, 1); gl.uniform1f(z.u("uSeed"), seed); gl.uniform2f(z.u("uKick2"), s.bump || 0, 0); gl.uniform3f(z.u("uFlash"), ...(s.flash || [0, 0, 0])); this.full();
    }
    beams(s, eye, VP) {
      if (!s.beams || !s.beams.length) return; const gl = this.gl, p = this.pBeam; gl.useProgram(p.p); this.weather(p, s, eye); gl.uniformMatrix4fv(p.u("uVP"), false, VP); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE); gl.depthMask(false); gl.bindVertexArray(this.cone.vao);
      for (const b of s.beams) { const y = V.norm(V.sub(b.to, b.from)), len = V.len(V.sub(b.to, b.from)), x = V.norm(V.cross(Math.abs(y[1]) > 0.95 ? [1, 0, 0] : [0, 1, 0], y)), zz = V.cross(x, y), r = b.width * len; gl.uniformMatrix4fv(p.u("uModel"), false, [x[0] * r, x[1] * r, x[2] * r, 0, y[0] * len, y[1] * len, y[2] * len, 0, zz[0] * r, zz[1] * r, zz[2] * r, 0, ...b.from, 1]); gl.uniform4f(p.u("uRay"), ...b.c, b.k); gl.uniform1f(p.u("uSoft"), 1); gl.drawElements(gl.TRIANGLES, this.cone.count, gl.UNSIGNED_INT, 0); }
      gl.depthMask(true); gl.disable(gl.BLEND);
    }
    dust(s, C, VP, W, near, far) {
      const gl = this.gl, p = this.pDust; if (!s.dust || !s.dust.length) return;
      if (!this.spots) { const r = F.rng(77), n = 5000, a = new Float32Array(n * 4); for (let i = 0; i < a.length; i++) a[i] = r(); this.spots = gl.createBuffer(); this.dustVao = gl.createVertexArray(); gl.bindVertexArray(this.dustVao); gl.bindBuffer(gl.ARRAY_BUFFER, this.card.vb); gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, 24, 0); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, this.card.ib); gl.bindBuffer(gl.ARRAY_BUFFER, this.spots); gl.bufferData(gl.ARRAY_BUFFER, a, gl.STATIC_DRAW); gl.enableVertexAttribArray(4); gl.vertexAttribPointer(4, 4, gl.FLOAT, false, 16, 0); gl.vertexAttribDivisor(4, 1); }
      gl.useProgram(p.p); this.weather(p, s, C.eye); gl.uniformMatrix4fv(p.u("uVP"), false, VP); gl.uniform3f(p.u("uRight"), W[0], W[4], W[8]); gl.uniform3f(p.u("uUp"), W[1], W[5], W[9]); gl.uniform3f(p.u("uAhead"), -W[2], -W[6], -W[10]); const N = s.wind || [0.2, 0.1, 0.2]; gl.uniform4f(p.u("uWind"), N[0], N[1], N[2], 0); this.bind(p, 0, "uDepth", this.scene.depth); gl.uniform4f(p.u("uSize"), this.w, this.h, 1 / this.w, 1 / this.h); gl.uniform2f(p.u("uNF"), near, far); gl.uniform1f(p.u("uThin"), 2.2 * Math.tan(C.fov / 2) * 2 / this.h); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); gl.bindVertexArray(this.dustVao);
      for (const d of s.dust) { const K = { rain: [1, 11, 0.05, 0, 0.6, 0.66, 0.78, 1.5, 20, 12, 20], snow: [2, 0.95, 0.034, 0.35, 0.9, 0.93, 1, 1.1, 22, 11, 22], dust: [3, 0.02, 0.006, 0.5, 1, 0.9, 0.75, 0.3, 9, 5, 9], embers: [4, 0.6, 0.022, 0.5, 1, 0.36, 0.08, 1, 24, 10, 24], fireflies: [4, 0.03, 0.03, 0.9, 0.75, 0.95, 0.3, 1, 22, 5, 22], leaves: [2, 0.8, 0.075, 0.9, 0.5, 0.22, 0.05, 0.9, 24, 9, 24] }[d.kind]; if (!K) continue; gl.uniform4f(p.u("uKind"), K[0], K[1], K[2], K[3]); gl.uniform4f(p.u("uDot"), K[4], K[5], K[6], K[7]); gl.uniform4f(p.u("uBox"), K[8], K[9], K[10], 0); gl.drawElementsInstanced(gl.TRIANGLES, 6, gl.UNSIGNED_INT, 0, Math.round(5000 * clamp(d.much === undefined ? 0.5 : d.much, 0, 1))); }
      gl.disable(gl.BLEND);
    }
    close() { const gl = this.gl; const lose = gl.getExtension("WEBGL_lose_context"); if (lose) lose.loseContext(); }
  }
  Object.assign(F, { Engine, LIGHTS });
})(typeof window === "undefined" ? globalThis : window);

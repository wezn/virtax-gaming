#version 330 core
// Low-resolution space diorama. The virtual screen's first row is the top.
uniform usampler2D board;
uniform ivec4 pilot;
uniform int score,phase;
uniform float travel;
out vec4 frag;
float sat(float x){return clamp(x,0.,1.);}
float glow(float d,float w){float v=sat(1.-abs(d)/w);return v*v;}
int noise2(ivec2 p){
  uint a=uint(p.x)*91648253u ^ uint(p.y)*207521371u;
  a^=a>>16; a*=2246822519u; a^=a>>13;
  return int(a&65535u);
}
vec3 space(vec2 p) {
  vec2 q=p-vec2(300.,180.);
  vec3 c=vec3(.035,.05,.15)+vec3(.04,.025,.13)*(p.y/360.);
  float mist=p.y+.4*p.x-265.+sin(p.x*.031)*12.;
  c+=glow(mist,230.)*vec3(.16,.07,.23);
  c+=glow(mist+42.,80.)*vec3(.06,.08,.06);
  c+=glow(length(p-vec2(575.,340.)),270.)*vec3(.04,.17,.28);
  int rnd=noise2(ivec2(p));
  if(rnd<740)c+=.18+vec3(.65,.56,.5)*(float(rnd)/740.);
  vec2 st=abs(mod(p,62.)-vec2(24.,44.));
  if(noise2(ivec2(p/62.))<20000){
    c+=glow(length(st),9.)*vec3(.48,.2,.25);
    if(min(st.x,st.y)<1. && max(st.x,st.y)<3.)c=vec3(1.,.95,.8);
  }
  // A banded moon with an inclined ring.
  vec2 r=p-vec2(35.,94.);
  vec2 uv=vec2(dot(r,vec2(.93,-.37)),dot(r,vec2(.37,.93)));
  float d=length(uv), ring=length(uv*vec2(1.,5.6));
  c+=glow(d,183.)*vec3(.35,.13,.24);
  if (d<74.) {
    float bands=uv.y+uv.x*uv.x*.0017+3.*sin(.09*uv.x);
    float day=1.-smoothstep(-8.,10.,uv.x+.18*uv.y-30.+.005*uv.y*uv.y);
    vec3 sand=mix(vec3(.7,.18,.38),vec3(1.,.67,.36),day);
    if (abs(bands+26.)<6.||abs(bands-19.)<3.||abs(bands-31.)<7.) sand*=vec3(1.07,.75,.81);
    if (abs(bands+11.)<3.||abs(bands+46.)<7.) sand+=vec3(.18,.2,.11);
    if(uv.x+.05*uv.y>41.-uv.y*uv.y*.008) sand=mix(sand,vec3(.24,.12,.39),.65);
    c=sand;
    if(d>70.)c+=vec3(.29,.24,.19);
  }
  if((d>=74.||uv.y>0.)&&ring>87.&&ring<121.){
    if(ring<109.||ring>114.) c=mix(c,vec3(1.,.78,.57),.83);
    if(ring<94.||abs(ring-104.)<2.) c=vec3(.87,.41,.47);
  }
  // A small cratered satellite.
  r=p-vec2(597.,305.);
  d=length(r);
  if(d<20.){
    c=r.x+r.y*.5>2.?vec3(.17,.23,.41):vec3(.41,.55,.84);
    if(d>18.) c+=vec3(.24,.31,.33);
    if(length(r+vec2(7.,6.))<4.||length(r-vec2(1.,6.))<2.) c*=.72;
  }
  return c;
}
float tile(vec2 q){vec2 v=abs(q);return max(max(v.x-27.,v.y-25.),v.x+v.y-44.);}
vec3 star(vec3 c,vec2 q) {
  vec2 a=abs(q);
  float z=max(a.x*.63+a.y*.29,a.y*.58+a.x*.32);
  bool sparkle=z<8. && (min(a.x,a.y)<3. || a.x+a.y<9.);
  c+=.92*glow(length(q),28.)*vec3(1.,.5,.01);
  if(sparkle)c=q.y+q.x<0.?vec3(1.,1.,.75):vec3(1.,.69,.18);
  if (max(a.x,a.y)<4.) c=vec3(1.,1.,.98);
  if (abs(q.x-12.)+abs(q.y+10.)<2.||abs(q.x+10.)+abs(q.y-8.)<1.5) c=vec3(1.,.84,.19);
  return c;
}
vec3 portal(vec3 c,vec2 q){
  vec3 light=score==3?vec3(.18,1.,.66):vec3(.87,.44,1.);
  float d=length(q*vec2(1.,.94));
  c+=glow(d-13.,18.)*light*.53;
  if(d<12.)c=vec3(.06,.03,.18)+light*glow(d-12.,9.)*.66;
  if(abs(d-14.)<1.5)c=light;
  if(abs(d-17.)<1.&&min(abs(q.x),abs(q.y))>4.) c=light*.8;
  if(score<3){
    vec2 a=abs(q);
    if((a.x<5.&&q.y>=-1.&&q.y<=5.)||(q.y<-1.&&abs(length(q+vec2(0.,2.))-3.)<1.3)) c=light;
    if(a.x<1.&&abs(q.y-2.)<2.) c=vec3(.09,.03,.19);
  }
  return c;
}
vec3 astronaut(vec3 c,vec2 q) {
  float x=q.x,y=q.y;
  float a=abs(x);
  vec3 white=vec3(.95,.98,.97), blue=vec3(.51,.68,.9), ink=vec3(.04,.055,.19);
  if(a<15. && y>-4. && y<10.)c=ink;
  if(a<11. && y>0. && y<15.)c=ink;
  if(a>=2.&&a<9.&&y>=10.&&y<=13.)c=y==13.?blue:white;
  if(a<9.&&y>=0.&&y<10.)c=y<8.?white:blue;
  if(a>=10.&&a<=12.&&y>-1.&&y<=7.)c=y>5.?blue:white;
  if(abs(y-5.)<1.5&&a<5.)c=vec3(.25,.45,.9);
  if(abs(y-5.)<1.5&&x>1.&&x<4.)c=vec3(1.,.29,.21);
  vec2 v=abs(q-vec2(0.,-7.));
  if(v.x<14.&&v.y<11.&&v.x+v.y<20.)c=ink;
  if(v.x<12.&&v.y<9.&&v.x+v.y<17.)c=y<-5.?white:blue;
  v=abs(q-vec2(1.,-6.));
  if(v.x<10.&&v.y<6.&&v.x+v.y<13.)c=ink;
  if(v.x<9.&&v.y<5.&&v.x+v.y<11.)c=mix(vec3(.14,.1,.34),vec3(.08,.42,.65),sat((-y-4.)/9.));
  if((x==0.||x==6.)&&abs(y+6.)<2.)c=vec3(.4,1.,1.);
  if(x>=-6.&&x<=-4.&&y==-9.)c=white;
  if(x==-5.&&y<-16.&&y>=-21.)c=blue;
  if(abs(x+5.)<2.&&abs(y+21.)<2.)c=vec3(1.,.32,.24);
  return c;
}
void main(){
  vec2 p=floor(gl_FragCoord.xy*.5);
  vec3 c=space(p);
  vec2 center=vec2(158.,58.),pitch=vec2(62.,60.);
  ivec2 at=ivec2(floor((p-center)/pitch+.5));
  vec2 q=p-center-vec2(at)*pitch;
  if(all(greaterThanEqual(at,ivec2(0)))&&all(lessThan(at,ivec2(7,5)))){
    uvec4 value=texelFetch(board,at,0);
    uint k=value.x;
    float top=tile(q+vec2(0.,3.)),base=tile(q-vec2(0.,3.));
    if(k==4u) {
      if(abs(top)<1.&&mod(q.x+q.y,9.)<4.)c+=vec3(.09,.16,.21);
      if(length(q)<2.)c=vec3(.39,.58,.84);
    } else if(k!=0u) {
      vec3 accent=vec3(.21,.66,.94);
      if(k==2u)accent=vec3(.95,.56,.19);
      if(k==3u)accent=score==3?vec3(.2,1.,.73):vec3(.75,.35,.95);
      bool current=all(equal(at,pilot.zw));
      if(current)accent=phase==2?vec3(1.,.23,.41):vec3(.36,1.,.88);
      if(base<0.)c=vec3(.08,.065,.21)+accent*(q.y>25.?.23:.09);
      if(top<0.){
        c=vec3(.085,.105,.255)+accent*(.085+float(value.y)/2400.+.002*(24.-q.y));
        if(top>-2.)c=accent*(current?1.:.66);
        if(top< -4.&&top> -6.)c*=.86;
        if(abs(q.x)<10.&&q.y==18.)c+=accent*.42;
        if(abs(q.x)>20.&&abs(abs(q.y)-12.)<1.)c+=accent*.36;
        if(k==2u)c=star(c,q+vec2(0.,4.));
        if(k==3u)c=portal(c,q+vec2(0.,4.));
      }
    }
  }
  vec2 loc=mix(vec2(pilot.xy),vec2(pilot.zw),smoothstep(0.,1.,travel));
  vec2 a=gl_FragCoord.xy*.5-center-loc*pitch;
  if(length((floor(a)-vec2(0.,9.))*vec2(1.,3.))<15.)c*=.42;
  a.y+=4.+44.*travel*(1.-travel);
  if(abs(a.x)<16. && abs(a.y)<24.) {
    // Integrate only the part of each suit texel covered by this monitor
    // pixel. At rest each texel still fills exactly two by two pixels.
    vec2 corner=a-.25, q=floor(corner);
    vec2 f=max(fract(corner)*2.-1.,vec2(0.));
    vec3 top=mix(astronaut(c,q),astronaut(c,q+vec2(1.,0.)),f.x);
    vec3 bottom=mix(astronaut(c,q+vec2(0.,1.)),astronaut(c,q+vec2(1.)),f.x);
    c=mix(top,bottom,f.y);
  }
  frag=vec4(c,1.);
}

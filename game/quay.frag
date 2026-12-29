#version 330 core
uniform sampler2D skyline, docks;
uniform usampler2D tide;
uniform int tick, actor, mode, age, wind;
out vec4 frag;

float sat(float t) {return clamp(t,0.,1.);}
float light(vec2 d,float radius){
 float l=sat(1.-length(d)/radius);
 return l*l;
}
int dice(int n){ return ((n*731+8971)^(n*719+27))&65535; }
vec3 diamond(vec3 rgb,vec2 q){
 vec2 a=abs(q);
 float b=a.x*1.38+a.y;
 vec3 gold=vec3(1.,.63,.10);
 rgb+=light(q,39.)*vec3(.68,.38,.06);
 if(b<17.) rgb=(q.x>0. ? (q.y<0.?vec3(1.,.8,.20):vec3(1.,.46,.055)) :
                 (q.y<0.?vec3(1.,1.,.79):vec3(1.,.75,.18)));
 if(b<9. || (q.x==0. && a.y<16.)) rgb=vec3(1.,.99,.83);
 if(b>17. && b<19.)rgb=gold;
 if((a.x==19. && a.y<4.) || (abs(a.x-19.)<3. && a.y==0.))rgb=vec3(1.,1.,.77);
 return rgb;
}
void main(){
 ivec2 xy=ivec2(gl_FragCoord.xy)/2;
 vec2 p=vec2(xy);
 float x=p.x,y=p.y,t=float(tick);
 vec3 rgb=texelFetch(skyline,xy,0).rgb;
 if(y>=215.){
   ivec2 cell=ivec2(xy.x/5,(xy.y-215)*63/145);
   ivec3 wave=ivec3(texelFetch(tide,cell,0).rgb)-ivec3(128,128,0);
   int shift=wave.r/2+wave.g;
   rgb=texelFetch(skyline,ivec2(clamp(xy.x+shift,0,639),xy.y),0).rgb;
   float crest=float(wave.b)*.0024+float(abs(shift))*.011;
   if((xy.y+tick/3)%3==0)rgb+=crest*vec3(.2,1.,1.);
   rgb+=vec3(.04,.31,.39)*crest;
   rgb+=vec3(.18,.066,.075)*sat(1.-abs(x-228.+shift)/100.)*sat((358.-y)/120.);
 }
 vec4 fg=texelFetch(docks,xy,0);
 if(y>17. && fg.a>.5)rgb=fg.rgb;
 bool moving=(mode==1);
 bool miss=(mode==2);
 bool win=(mode==3);
 bool bounce=(mode==4);
 float arc= moving ? max(0.,1.-pow(abs(float(actor)-321.)/220.,2.))*18. : 0.;
 if(bounce)arc=abs(sin(float(age)*.19635))*62.;
 int base=255-int(arc);
 vec2 q=p-vec2(actor,base);
 float hit=(miss||win)?sat(1.-float(age)*.055):0.;
 // Plasma gate.
 float delta=abs(x-376.);
 vec3 hot=vec3(1.,.165,.32);
 if(y>=137. && y<=245.){
  float edge=abs(2.-mod(y+t*3.,5.));
  rgb+=vec3(1.,.045,.155)*sat(1.-delta/34.)*sat(1.-delta/39.)*(.56+hit);
  if(delta<5.)rgb=mix(rgb,hot,.6);
  if(delta<=2.+edge*.8)rgb=hot;
  if(delta<1.2)rgb=vec3(1.,.92,.87);
  if(delta>6. && delta<18. && (dice(xy.x*3+xy.y*1009+tick)%83)==2)rgb=vec3(1.,.78,.67);
 }
 rgb+=light(p-vec2(376.,249.),44.)*vec3(.69,.042,.19);
 rgb+=light(p-vec2(376.,133.),34.)*vec3(.6,.02,.16);
 rgb+=light(p-vec2(532.,249.),44.)*vec3(.39,.18,.01);
 if(!win && !(bounce && actor>386))
    rgb=diamond(rgb,p-vec2(532.,220.+floor(4.*sin(.14*t))));
 else rgb=diamond(rgb,p-vec2(float(actor),float(base)-79.));

 // Windswept sparks. They belong to the simulated tick, never to the web UI.
 for(int i=0;i<25;i++){
   float sx=mod(float(dice(i))+t*float(wind+4)*.56,640.);
   float sy=112.+mod(float(dice(i+27))-t*1.08,142.);
   vec2 d=abs(p-floor(vec2(sx,sy)));
   if(d.x<1.+mod(float(i),4.) && d.y<1.)rgb+=vec3(.94,.64,.25);
 }
 if(moving && q.x<0. && q.x> -132. && q.y>= -47. && q.y<=0.){
    float glow=sat(1.-abs(q.y+21.)/28.)*sat(1.+q.x/132.);
    rgb+=glow*vec3(.04,.95,.9);
    if(dice(xy.y+tick*7)%5==0 && q.x> -float(dice(xy.y)%107))rgb=vec3(.65,1.,.94);
 }
 if(miss||win){
   rgb+=light(q+vec2(0,29),60.)*(win?vec3(1.,.77,.18):vec3(1.,.24,.29))*hit;
   for(int i=0;i<23;i++){
     float a=float(i)*2.4;
     vec2 pos=vec2(cos(a),sin(a))*(float(dice(i+9)%34)+11.+float(age)*2.);
     if(length(q+vec2(0,26)-pos)<2. && q.y<=0.)rgb+=(win?vec3(1.,.89,.34):vec3(.94,.42,.36));
   }
 }
 if(y>=254.&&y<=255.&&abs(x-actor)<21.)rgb=vec3(.06,.04,.18);
 // Courier, wind-blown scarf and charge indicator.
 vec2 actual=q+vec2(25,51);
 if(q.x< -7. && q.x>(moving?-70.:-42.)){
    float sy=q.y+23.+floor(3.*sin(q.x/6.+t*.6));
    if(abs(sy)<3.)rgb=sy<0.?vec3(1.,.63,.21):vec3(1.,.21,.14);
 }
 if(moving&&actual.y>35.)actual.x+=6.;
 if(all(greaterThanEqual(actual,vec2(0)))&&all(lessThan(actual,vec2(51)))){
    vec4 robot=texelFetch(docks,ivec2(actual)/3,0);
    if(robot.a>.5)rgb=robot.rgb;
 }
 if(mode==0 && q.y>= -69. && q.y< -61. && abs(q.x)<= -61.-q.y)
    rgb=vec3(.41,1.,.83);
 // Directional dusk falloff.
 rgb*=1.-.30*pow(length((p-vec2(315,188))/vec2(451,335)),3.);
 frag=vec4(rgb,1.);
}

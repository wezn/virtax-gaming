#version 330 core
// Integer pressure, velocity and foam. Reading the current at launch is the only
// way the CPU obtains the next gust. The field itself stays in two GL textures.
uniform usampler2D prior;
uniform int tick, splash;
layout(location = 0) out uvec4 result;

ivec2 wrap(ivec2 p) { return (p + ivec2(128,64)) % ivec2(128,64); }
ivec3 at(ivec2 p) {return ivec3(texelFetch(prior,wrap(p),0).rgb)-ivec3(128,128,0);}
int depth(ivec2 p){return at(p).r;}

void main(){
 ivec2 p=ivec2(gl_FragCoord.xy);
 ivec3 old=at(p);
 int nearSum=depth(p+ivec2(1,0))+depth(p-ivec2(1,0))+
             depth(p+ivec2(0,1))+depth(p-ivec2(0,1));
 int speed=(old.y*53+(nearSum-4*old.r)*11)/54;
 // A gust writes a new wave into the current surface. Each color channel is
 // consumed by the following step, including the advected wake.
 int impulse=0;
 if(splash>0){
   ivec2 delta=p-ivec2(52+(splash*7)%17,23+(splash*5)%14);
   int dist=delta.x*delta.x+delta.y*delta.y;
   impulse=max(0,48-dist)*2;
   if((splash&1)==0)impulse= -impulse;
 }
 if((tick%5)==1 && ((p.x*13+p.y*71+tick*31)%377)==2) impulse+=45;
 int v=clamp(speed+impulse,-110,110);
 int height=clamp(old.r+v,-126,126);
 int foam=clamp(at(p-ivec2(1,0)).b*15/16+abs(v)/2+abs(impulse),0,255);
 result=uvec4(height+128,v+128,foam,255);
}

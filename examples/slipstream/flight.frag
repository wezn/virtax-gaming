#version 330 core
uniform vec4 flight, state;
uniform vec2 screen;
out vec4 pixel;
float hash(vec2 p){
    vec3 q=fract(p.xyx*vec3(.1031,.1030,.0973));
    q+=dot(q,q.yzx+33.33);
    return fract((q.x+q.y)*q.z);
}
float noise(vec2 p){
    vec2 i=floor(p),f=fract(p); f=f*f*(3.-2.*f);
    return mix(mix(hash(i),hash(i+vec2(1,0)),f.x),
               mix(hash(i+vec2(0,1)),hash(i+1.),f.x),f.y);
}
float terrain(vec3 p){
    float side=abs(p.x);
    float cut=side-12.-noise(p.xz*.068)*9.;
    float top=4.+noise(p.xz*.037)*26.+noise(p.xz*.21)*2.;
    return max(p.y-top,-cut-p.y*-.21+.45*sin(p.y*2.+p.z*.4));
}
// Weather is off in the ordinary flight. The guest defines one name when it
// builds a variant, so the opening program never changes.
#if defined(AURORA) || defined(TEMPEST)
float volume(vec3 p){
    vec3 i=floor(p),f=fract(p); f=f*f*(3.-2.*f);
    vec2 a=i.xy+i.z*vec2(37.,17.);
    vec2 u=a+f.xy;
    return mix(noise(u),noise(u+vec2(37.,17.)),f.z);
}
float layers(vec3 p){
    float sum=0.,gain=.5;
    for(int i=0;i<5;i++){
        sum+=gain*volume(p);
        p=mat3(0.,.8,.6,-.8,.36,-.48,-.6,-.48,.64)*p*2.03+vec3(3.1,1.7,.4);
        gain*=.5;
    }
    return sum;
}
#endif
#ifdef AURORA
// Curtains of light above the canyon, folded by two scales of noise.
vec3 weather(vec3 ro,vec3 rd,vec3 col,float far){
    if(rd.y<.015||far<165.)return col;
    float dusk=smoothstep(.015,.3,rd.y);
    col=mix(col,vec3(.012,.025,.085)+col*.16,dusk);
    vec2 star=floor(rd.xz/max(.05,rd.y)*90.);
    col+=vec3(.7,.8,1.)*step(.9965,hash(star))*dusk;
    vec3 glow=vec3(0.);
    for(int i=0;i<28;i++){
        float h=40.+float(i)*3.2;
        vec3 p=ro+rd*(h/rd.y);
        vec2 q=p.xz*.0065;
        float fold=layers(vec3(q*1.7,ro.z*.004));
        float ribbon=abs(sin(q.x*3.+fold*6.+q.y*.6));
        float ray=.55+.45*noise(vec2(q.x*46.+fold*11.,ro.z*.02));
        float light=pow(1.-ribbon,7.)*ray*exp(-float(i)*.085);
        glow+=light*mix(vec3(.1,1.,.52),vec3(.62,.2,1.),float(i)/28.);
    }
    return col+glow*.42*dusk;
}
#endif
#ifdef TEMPEST
// A lit cloud deck, slanted rain and lightning placed along the course.
vec3 weather(vec3 ro,vec3 rd,vec3 col,float far){
    float strike=step(.72,hash(vec2(floor(ro.z/9.),4.)))*fract(-ro.z/9.);
    col=mix(col,vec3(.09,.11,.16),.62);
    if(rd.y>.01&&far>=165.){
        float through=1.;
        vec3 lit=vec3(0.);
        for(int i=0;i<20;i++){
            vec3 p=ro+rd*((26.+float(i)*2.1)/rd.y);
            vec3 q=vec3(p.xz*.022,float(i)*.11+ro.z*.006).xzy;
            float d=smoothstep(.36,.74,layers(q));
            float shade=smoothstep(.3,.8,layers(q+vec3(.22,.31,.12)));
            vec3 c=mix(vec3(.31,.34,.42),vec3(.05,.06,.1),shade);
            c+=strike*vec3(.75,.8,1.)*exp(-.0007*dot(p.xz-ro.xz-vec2(30,140),p.xz-ro.xz-vec2(30,140)));
            lit+=through*d*c*.34;
            through*=1.-d*.34;
        }
        col=mix(col,lit+col*through,smoothstep(.01,.12,rd.y));
    }
    float rain=0.;
    for(int i=1;i<5;i++){
        vec2 q=rd.xy/rd.z*float(i)*vec2(38.,3.2)+vec2(ro.y*.4,ro.z*.31*float(i));
        q.x+=q.y*.6;
        q.y+=17.*hash(vec2(floor(q.x),float(i)));
        rain+=step(.93,hash(floor(q)))*smoothstep(.5,.1,abs(fract(q.x)-.5))*.16/float(i);
    }
    return col+rain*vec3(.6,.7,.85)+strike*vec3(.05,.06,.09);
}
#endif
void main(){
    vec2 uv=(gl_FragCoord.xy-screen*.5)/screen.y;
    uv.y=-uv.y;
    float a=flight.w;
    vec2 u=mat2(cos(a),-sin(a),sin(a),cos(a))*uv;
    vec3 ro=flight.xyz,rd=normalize(vec3(u.x,u.y,.69+state.y*.001));
    vec3 sun=normalize(vec3(.31,.15,1));
    float b=length(rd-sun);
    vec3 haze=vec3(1.,.54,.32);
    vec3 col=mix(haze,vec3(.15,.14,.4),smoothstep(.0,.55,rd.y));
    vec2 sky=rd.xz/max(.01,rd.y);
    float cloud=noise(sky*vec2(.9,3.))+noise(sky*4.)*.34;
    col+=smoothstep(.66,1.,cloud)*vec3(.35,.15,.09)*smoothstep(.02,.24,rd.y);
    col+=vec3(1,.64,.22)*(.05/(b+.028)+1.-smoothstep(.084,.087,b));
    float far=165.;
    if(rd.y<0.){
        far=min(far,-ro.y/rd.y);
        vec3 p=ro+rd*far;
        float wave=noise(p.xz*vec2(1.6,6.))+.44*noise(p.xz*vec2(.6,2.));
        col=mix(vec3(.014,.15,.21),vec3(.29,.51,.57),wave*.58);
        col+=vec3(1.,.55,.28)*smoothstep(.6,1.15,wave)*exp(-abs(rd.x-.3)*10.)*3.;
        col=mix(col,haze,1.-exp(-.01*far));
    }
    float t=1.;
    for(int i=0;i<60;i++){
        vec3 p=ro+t*rd;
        float d=terrain(p);
        if(t>=far||p.y>34.)break;
        if(d<.035){
            far=t;
            vec2 e=vec2(.08,0.);
            vec3 n=normalize(vec3(terrain(p+e.xyy)-terrain(p-e.xyy),terrain(p+e.yxy)-terrain(p-e.yxy),terrain(p+e.yyx)-terrain(p-e.yyx)));
            float layer=noise(vec2(p.z*.08,p.y*2.+sin(p.z*.1)));
            float light=max(0.,dot(n,normalize(vec3(.8,.65,.4))));
            col=mix(vec3(.095,.064,.16),vec3(.85,.31,.14),light)*(.65+layer*.65);
            col+=vec3(.06,.12,.14)*exp(-p.y);
            col=mix(col,haze,1.-exp(-t*.014));break;
        }
        t+=max(.06,d*.48);
    }
#if defined(AURORA) || defined(TEMPEST)
    col=weather(ro,rd,col,far);
#endif
    // Luminous segmented timing gates, back to front.
    for(int j=3;j>=0;j--){
        float id=floor(ro.z/55.)+float(j);
        float depth=((id+1.)*55.-ro.z)/rd.z;
        if(depth>=far||id>=24.)continue;
        vec2 center=vec2(5.6*sin(id*1.73),5.+2.7*sin(id*2.37));
        vec2 v=ro.xy+rd.xy*depth-center;
        float r=length(v),d=abs(r-2.55),theta=atan(v.y,v.x);
        float w=max(.01,depth*.0013);
        vec3 neon=j==0?vec3(.1,1.,.92):vec3(1.,.64,.22);
        if(d<.25+w)col=mix(vec3(.036,.064,.095),vec3(.24,.36,.42),step(.3,sin(theta*12.)));
        col+=neon*.21*exp(-d*3.);
        if(d<.105+w&&cos(theta*16.)>-.89)col=neon*1.4;
        if(r<2.44&&j==0)col+=neon*.07;
        if(abs(v.x)<.045&&v.y< -2.75)col=neon;
    }
    // Cockpit rails and the central flight sight.
    float rail=abs(u.x)*.46-u.y;
    if(rail>.56){
        col=vec3(.027,.044,.08)+vec3(.09,.105,.15)*smoothstep(.56,.64,rail);
        if(rail<.567)col=vec3(.62,.45,.35);
        if(abs(rail-.59)<.002&&fract(abs(u.x)*36.)<.73)col=vec3(.12,.96,.94);
        if(rail>.66)col*=.35;
    }
    col*=1.-.31*dot(uv,uv);
    col+=abs(state.x)*smoothstep(.19,.79,length(uv))*(state.x>0.?vec3(.1,.7,.46):vec3(.95,.15,.04));
    if(abs(length(uv)-.013)<.0012||length(uv)<.0025||(abs(uv.y)<.0012&&abs(uv.x)<.034&&abs(uv.x)>.017))col=vec3(1.);
    pixel=vec4(col,1.);
    // The relay reads this frame serial before encoding and removes the strip.
    if(gl_FragCoord.y<1.&&gl_FragCoord.x<16.)
        pixel=vec4(vec3((int(state.z)>>int(gl_FragCoord.x))&1),1.);
}

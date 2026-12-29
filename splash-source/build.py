"""Makes splash.html from page.html and launches.html from launches-page.html, with astro.js, the pictures, fonts and star data."""
import base64
b=lambda f:base64.b64encode(open(f,"rb").read()).decode()
def make(page,out,sample,draft):
    s=open(page).read()
    for k,v in {"ASTRO":open("astro.js").read(),"MICHROMA":b("michroma.woff2"),"SAIRA":b("saira.woff2"),"RIDER":b("rider.webp"),"SKY":open("sky.json").read(),
                "SAMPLE":sample,"DRAFT":draft,"SEISMO":"https://seismo.rocketman55.net/live"}.items(): s=s.replace("{{"+k+"}}",v)
    open(out,"w").write(s); print(out,len(s))
make("page.html","splash.html","null","null")
make("launches-page.html","launches.html","null","null")

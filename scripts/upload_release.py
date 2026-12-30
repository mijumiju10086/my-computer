import subprocess,urllib.request,json,os
cred=subprocess.check_output(['git','credential','fill'],input=b'protocol=https\nhost=github.com\n\n').decode()
tok=[l.split('=',1)[1] for l in cred.splitlines() if l.startswith('password=')][0]
def req(url,data=None,method='GET',ctype='application/json'):
    r=urllib.request.Request(url,data=data,method=method,headers={'Authorization':'Bearer '+tok,'Accept':'application/vnd.github+json','Content-Type':ctype})
    return json.load(urllib.request.urlopen(r))
rel=req('https://api.github.com/repos/mijumiju10086/my-computer/releases/tags/v2.2.4')
print('release',rel['id'],[a['name'] for a in rel['assets']])
for name,path in [('MyComputer-v2.2.0-win64.zip',r'D:\Work\PivotLink\dist\MyComputer-v2.2.0-win64.zip'),('MyComputer-Setup-v2.2.0-win64.exe',r'D:\Work\PivotLink\dist\MyComputer-Setup-v2.2.0-win64.exe')]:
    if any(a['name']==name for a in rel['assets']): print(name,'exists'); continue
    data=open(path,'rb').read()
    up=rel['upload_url'].split('{')[0]+'?name='+name
    a=req(up,data,'POST','application/octet-stream')
    print(name,'uploaded',a['size'])

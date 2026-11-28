from pathlib import Path
import asyncio,json
from PIL import Image,ImageDraw,ImageFont
import edge_tts
R=Path(__file__).resolve().parent
FONT='C:/Windows/Fonts/msyh.ttc'; BOLD='C:/Windows/Fonts/msyhbd.ttc'
BG='#eef0f7'; INK='#28243b'; PLUM='#70475f'; MUTED='#615972'; LINE='#cdd2e3'
def font(n,b=False):return ImageFont.truetype(BOLD if b else FONT,n)
def text(d,xy,t,n=28,fill=INK,b=False):d.text(xy,t,font=font(n,b),fill=fill)
def canvas(title,num,tag='产品演示'):
 im=Image.new('RGB',(1920,1080),BG);d=ImageDraw.Draw(im)
 d.rectangle((64,52,70,96),fill=PLUM);text(d,(90,48),title,34,b=True)
 text(d,(1470,60),f'心晞  /  {num:02d}',23,PLUM)
 d.line((64,118,1856,118),fill=LINE,width=2)
 text(d,(66,965),tag,22,MUTED);d.line((64,1004,1856,1004),fill=LINE)
 return im
def fit(im,src,box):
 p=Image.open(src).convert('RGB');p.thumbnail((box[2]-box[0],box[3]-box[1]),Image.Resampling.LANCZOS)
 im.paste(p,(box[0]+(box[2]-box[0]-p.width)//2,box[1]+(box[3]-box[1]-p.height)//2))
def page(name,title,num,tag):
 src=R/'网页原图'/f'{name}.png'
 im=canvas(title,num,tag);fit(im,src,(80,142,1840,942));im.save(R/'画面'/f'{name}.png')
def diagram(name,title,num,items,footer):
 im=canvas(title,num,'技术流程示意 · 不作为效果验证');d=ImageDraw.Draw(im)
 n=len(items); w=300 if n==5 else 370; gap=48; left=(1920-(n*w+(n-1)*gap))//2
 for i,(a,b) in enumerate(items):
  x=left+i*(w+gap);d.rounded_rectangle((x,395,x+w,635),radius=14,fill='#e0e5f2',outline=LINE,width=2)
  text(d,(x+24,412),f'0{i+1}',28,PLUM)
  text(d,(x+24,465),a,42,b=True)
  for j,l in enumerate(b.split('|')):text(d,(x+24,538+j*40),l,30,MUTED)
  if i<n-1:text(d,(x+w+9,484),'→',32,PLUM)
 text(d,(100,780),footer,29,PLUM);im.save(R/'画面'/f'{name}.png')
scripts=[
 ('home','面对情绪困扰，怎样从说出问题，走到一个可执行的小行动？心晞将语音对话、情绪日记和行动回访连接起来，为日常情绪支持与自我成长提供一个入口。'),
 ('permission','从首页可以进入自我教练，也可以直接记录心情。通话需要麦克风，语气与表情分析及摄像头可按需开启。'),
 ('intro','下面是一段这次录制的真实对话。用户正在犹豫就业还是考研。听听系统如何接住这个问题，再追问他真正担心的事。'),
 ('fusion','对话背后，语音识别先将表达转成文字。获得用户授权后，语调与表情可以作为辅助线索，结合质量与置信度参与融合。这些线索用于辅助理解，不构成心理诊断。'),
 ('stages','教练流程分为开始交流、问题探索、目标形成、行动规划和阶段收束。系统结合当前阶段与相关知识生成回复，围绕用户正在讨论的问题展开。'),
 ('record','通话结束后，用户确认会话记录并保存。打开情绪日记，就能看到刚刚保存的内容。'),
 ('growth','记录之后，用户还可以在我的成长查看下一步行动，继续记录反馈。这里展示的是前端内置示例。'),
 ('support','需要更多支持时，可以查看真人教练资料与预约入口。AI 自我教练用于日常支持。'),
 ('ending','从对话到记录，从想法到行动。心晞希望让困扰更容易说清，让下一步更具体。')]
async def voice(i,name,content):
 out=R/'语音与字幕'/f'{i:02d}_{name}.mp3';bounds=[]
 if out.exists() and out.with_suffix('.json').exists():return
 comm=edge_tts.Communicate(content,'zh-CN-YunxiNeural',rate='+0%',boundary='SentenceBoundary')
 with out.open('wb') as f:
  async for chunk in comm.stream():
   if chunk['type']=='audio':f.write(chunk['data'])
   elif chunk['type']=='SentenceBoundary':bounds.append({'start':chunk['offset']/1e7,'end':(chunk['offset']+chunk['duration'])/1e7,'text':chunk['text']})
 out.with_suffix('.json').write_text(json.dumps(bounds,ensure_ascii=False,indent=2),encoding='utf-8')
 print('配音',name,flush=True)
async def main():
 page('home','给自己一段慢下来的时间',1,'首页')
 page('permission','从选择开始，把交流交还给用户',2,'通话准备 · 功能界面示例')
 im=canvas('关于考研，还是直接就业',3,'真实录屏节选 · 现场原声');d=ImageDraw.Draw(im)
 text(d,(160,300),'当两条路都重要，',64,b=True);text(d,(160,395),'先把心里的顾虑说清楚。',64,b=True)
 text(d,(165,570),'真实议题',25,PLUM);text(d,(165,625),'考研  /  就业  /  对未来的犹豫',36)
 text(d,(165,800),'以下对话来自本次录制，保留原始语速与原声。',28,MUTED);im.save(R/'画面/intro.png')
 im=canvas('真实对话 · 澄清选择背后的顾虑',3,'真实录屏节选 · 现场原声 · 节选间有剪辑');im.save(R/'画面/dialog.png')
 diagram('fusion','多模态线索，辅助理解当下',4,[('文字通道','表达内容|语义与上下文'),('语音通道','语调线索|质量与置信度'),('视觉通道','授权后采集|表情辅助线索'),('动态融合','综合可用线索|结构化上下文')],'情绪线索辅助理解，不替用户下结论。')
 diagram('stages','五阶段教练流程',4,[('开始交流','建立关注'),('问题探索','澄清具体困扰'),('目标形成','明确希望的变化'),('行动规划','找到可行的一步'),('阶段收束','回顾与确认')],'倾听、探索、形成目标，再走向行动与回顾。')
 im=canvas('把这次聊的，收个尾',5,'真实录屏 · 会话记录与情绪日记');im.save(R/'画面/record.png')
 canvas('把下一步留在日常里',5,'功能界面示例').save(R/'画面/growth.png')
 page('support','需要更多支持时，还有更多入口',6,'真人教练 · 功能界面示例')
 im=canvas('日常情绪支持与自我成长',7,'项目演示 · 心晞');d=ImageDraw.Draw(im)
 text(d,(260,285),'从对话到记录',76,b=True);text(d,(680,405),'从想法到行动',76,PLUM,True)
 for x,a,b in [(210,'01  说出困扰','AI 自我教练'),(740,'02  梳理想法','情绪日记'),(1270,'03  尝试行动','记录与回访')]:
  d.line((x,640,x+430,640),fill=PLUM,width=3);text(d,(x,675),a,34,b=True);text(d,(x,735),b,27,MUTED)
 text(d,(430,875),'让开口更容易，让改变从一小步开始。',32,PLUM);im.save(R/'画面/ending.png')
 (R/'口播稿.md').write_text('# Star 版演示口播稿\n\n'+'\n\n'.join(f'## {i+1}. {n}\n\n{t}' for i,(n,t) in enumerate(scripts)),encoding='utf-8')
 await asyncio.gather(*(voice(i+1,n,t) for i,(n,t) in enumerate(scripts)))
if __name__=='__main__':asyncio.run(main())


from pathlib import Path
import asyncio,json,shutil,subprocess
from PIL import Image,ImageDraw,ImageFont
import edge_tts
R=Path(__file__).resolve().parent
BASE=R.parents[1]
S=BASE/'frontend_unseen/验收截图'
FONT='C:/Windows/Fonts/msyh.ttc'; BOLD='C:/Windows/Fonts/msyhbd.ttc'
BG='#f8f6f4'; INK='#382f36'; PLUM='#78536a'; MUTED='#8d7e88'; LINE='#ded5dc'
def font(n,b=False):return ImageFont.truetype(BOLD if b else FONT,n)
def text(d,xy,t,n=28,fill=INK,b=False):d.text(xy,t,font=font(n,b),fill=fill)
def canvas(title,num,tag='产品演示'):
 im=Image.new('RGB',(1920,1080),BG);d=ImageDraw.Draw(im)
 d.rectangle((64,52,70,96),fill=PLUM);text(d,(90,48),title,34,b=True)
 text(d,(1470,60),f'心澄  /  {num:02d}',23,PLUM)
 d.line((64,118,1856,118),fill=LINE,width=2)
 text(d,(66,965),tag,22,MUTED);d.line((64,1004,1856,1004),fill=LINE)
 return im
def fit(im,src,box):
 p=Image.open(src).convert('RGB');p.thumbnail((box[2]-box[0],box[3]-box[1]),Image.Resampling.LANCZOS)
 im.paste(p,(box[0]+(box[2]-box[0]-p.width)//2,box[1]+(box[3]-box[1]-p.height)//2))
def page(name,title,num,source,tag):
 src=BASE/'使用截图/自我教练.png' if name=='permission' else S/source
 shutil.copy2(src,R/'网页原图'/f'{name}.png')
 im=canvas(title,num,tag);fit(im,src,(80,142,1840,942));im.save(R/'画面'/f'{name}.png')
def diagram(name,title,num,items,footer):
 im=canvas(title,num,'技术流程示意 · 不作为效果验证');d=ImageDraw.Draw(im)
 n=len(items); w=300 if n==5 else 370; gap=48; left=(1920-(n*w+(n-1)*gap))//2
 for i,(a,b) in enumerate(items):
  x=left+i*(w+gap);d.rounded_rectangle((x,395,x+w,635),radius=14,fill='#eee8ed',outline=LINE,width=2)
  text(d,(x+24,412),f'0{i+1}',28,PLUM)
  text(d,(x+24,465),a,42,b=True)
  for j,l in enumerate(b.split('|')):text(d,(x+24,538+j*40),l,30,MUTED)
  if i<n-1:text(d,(x+w+9,484),'→',32,PLUM)
 text(d,(100,780),footer,29,PLUM);im.save(R/'画面'/f'{name}.png')
scripts=[
 ('home','面对情绪困扰，怎样从说出问题，走到一个可执行的小行动？心澄将语音对话、情绪日记和行动回访连接起来，为日常情绪支持与自我成长提供一个入口。'),
 ('permission','用户从首页进入自我教练，也可以直接记录心情。通话开始前，页面说明麦克风、语调分析与摄像头的用途，由用户选择开启。'),
 ('intro','下面是一段这次录制的真实对话。用户正在犹豫考研还是直接就业，系统通过追问，帮助他澄清选择背后的顾虑。接下来保留现场原声。'),
 ('fusion','对话背后，语音识别先将表达转成文字。获得用户授权后，语调与表情可以作为辅助线索，结合质量与置信度参与融合。这些线索用于辅助理解，不构成心理诊断。'),
 ('stages','教练流程分为开始交流、问题探索、目标形成、行动规划和阶段收束。系统结合当前阶段与相关知识生成回复，围绕用户正在讨论的问题展开。'),
 ('record','通话结束后，页面把这次聊到的事、希望的变化和我的一小步整理成可修改的记录。用户逐项确认，填写什么时候做、怎么算完成，再保存到情绪日记。这里展示的是这次录屏中的实际操作。'),
 ('growth','记录之后，用户还可以在我的成长查看下一步行动，继续记录反馈。这张页面展示的是功能界面示例；本次录屏没有展示后续行动完成，不据此宣称实际使用效果。'),
 ('support','需要更多支持时，用户可以查看真人教练资料与预约入口，也可以在科普中心阅读相关内容。AI用于日常支持，不提供医学诊断，也不替代心理咨询或治疗。'),
 ('ending','从对话到记录，从想法到行动。心澄希望让困扰更容易说清，让下一步更具体。实际使用效果，仍需要持续反馈与后续验证。')]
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
 page('home','给自己一段慢下来的时间',1,Path('journal-upgrade/index-first-1366.png'),'首页')
 page('permission','从选择开始，把交流交还给用户',2,Path('service-upgrade/self-coaching-first-1366.png'),'通话准备页面')
 im=canvas('关于考研，还是直接就业',3,'真实录屏节选 · 现场原声');d=ImageDraw.Draw(im)
 text(d,(160,300),'当两条路都重要，',64,b=True);text(d,(160,395),'先把心里的顾虑说清楚。',64,b=True)
 text(d,(165,570),'真实议题',25,PLUM);text(d,(165,625),'考研  /  就业  /  对未来的犹豫',36)
 text(d,(165,800),'以下对话来自本次录制，保留原始语速与原声。',28,MUTED);im.save(R/'画面/intro.png')
 im=canvas('真实对话 · 澄清选择背后的顾虑',3,'真实录屏节选 · 现场原声 · 节选间有剪辑');im.save(R/'画面/dialog.png')
 diagram('fusion','多模态线索，辅助理解当下',4,[('文字通道','表达内容|语义与上下文'),('语音通道','语调线索|质量与置信度'),('视觉通道','授权后采集|表情辅助线索'),('动态融合','综合可用线索|结构化上下文')],'情绪线索辅助理解，不替用户下结论。')
 diagram('stages','五阶段教练流程',4,[('开始交流','建立关注'),('问题探索','澄清具体困扰'),('目标形成','明确希望的变化'),('行动规划','找到可行的一步'),('阶段收束','回顾与确认')],'倾听、探索、形成目标，再走向行动与回顾。')
 im=canvas('把这次聊的，收个尾',5,'真实录屏 · 用户编辑与保存记录');im.save(R/'画面/record.png')
 canvas('把下一步留在日常里',5,'功能界面示例 · 非本次用户后续行动结果').save(R/'画面/growth.png')
 page('support','需要更多支持时，还有更多入口',6,Path('service-upgrade/coaches-first-1366.png'),'真人教练功能界面')
 page('articles','把理解延伸到日常',6,Path('service-upgrade/articles-first-1366.png'),'科普内容功能界面')
 im=canvas('日常情绪支持与自我成长',7,'项目演示 · 心澄');d=ImageDraw.Draw(im)
 text(d,(260,285),'从对话到记录',76,b=True);text(d,(680,405),'从想法到行动',76,PLUM,True)
 for x,a,b in [(210,'01  说出困扰','AI 自我教练'),(740,'02  梳理想法','情绪日记'),(1270,'03  尝试行动','记录与回访')]:
  d.line((x,640,x+430,640),fill=PLUM,width=3);text(d,(x,675),a,34,b=True);text(d,(x,735),b,27,MUTED)
 text(d,(430,875),'让开口更容易，让改变从一小步开始。',32,PLUM);im.save(R/'画面/ending.png')
 (R/'口播稿.md').write_text('# 新版演示口播稿\n\n'+'\n\n'.join(f'## {i+1}. {n}\n\n{t}' for i,(n,t) in enumerate(scripts)),encoding='utf-8')
 for i,(n,t) in enumerate(scripts):await voice(i+1,n,t)
if __name__=='__main__':asyncio.run(main())

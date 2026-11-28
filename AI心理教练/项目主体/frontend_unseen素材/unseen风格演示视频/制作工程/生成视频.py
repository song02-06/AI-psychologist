from pathlib import Path
import subprocess,json,re,shutil
R=Path(__file__).resolve().parent
RAW=R.parent/'真实对话0.2.mp4'
BUILD=R/'中间片段'; BUILD.mkdir(exist_ok=True)
def run(args):subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y',*map(str,args)],check=True,cwd=R)
def duration(p):return float(subprocess.check_output(['ffprobe','-v','quiet','-show_entries','format=duration','-of','csv=p=0',str(p)]))
def stamp(t):
 ms=round(t*1000);return f'{ms//3600000:02d}:{ms//60000%60:02d}:{ms//1000%60:02d},{ms%1000:03d}'
def ass_stamp(t):return f'{int(t)//3600}:{int(t)//60%60:02d}:{t%60:05.2f}'
subs=[];timeline=[];parts=[];clock=0
def add(entry,audio=None,raw_start=None,length=None):
 global clock
 name=entry;idx=len(parts);out=BUILD/f'{idx:02d}.mp4'
 d=length if length else duration(audio)+0.8
 base=R/'画面'/f'{name}.png'
 common=['-c:v','libx264','-preset','veryfast','-crf','19','-pix_fmt','yuv420p','-r','25','-threads','4','-c:a','aac','-b:a','192k','-ar','48000','-ac','2','-t',d]
 if raw_start is None:
  if name=='growth':
   run(['-loop','1','-framerate','25','-i',base,'-i',R/'滚动录像/我的成长滚动.webm','-i',audio,'-filter_complex','[1:v]trim=start=1.2,setpts=PTS-STARTPTS,scale=1530:800,tpad=stop_mode=clone:stop_duration=5[v];[0:v][v]overlay=195:142:shortest=1[out]','-map','[out]','-map','2:a','-af','loudnorm=I=-18:TP=-1.5:LRA=11,apad',*common,out])
  else:
   run(['-loop','1','-framerate','25','-i',base,'-i',audio,'-vf',"fade=t=in:st=0:d=0.28",'-af','loudnorm=I=-18:TP=-1.5:LRA=11,apad',*common,out])
  for b in json.loads(audio.with_suffix('.json').read_text(encoding='utf-8')):
   txt=b['text'];chunks=re.findall('.{1,25}(?:[，。！？；、]|$)|.{1,25}',txt)
   total=sum(len(c) for c in chunks);pos=0
   for c in chunks:
    a=b['start']+(b['end']-b['start'])*pos/total;pos+=len(c);e=b['start']+(b['end']-b['start'])*pos/total
    subs.append((clock+a,clock+e,c))
 else:
  # 只裁去录屏底部计时浮标，保留页面主要操作与对话内容。
  filt='[1:v]crop=2544:1330:0:0,scale=1530:800,setsar=1[v];[0:v][v]overlay=195:142:shortest=1[out]'
  run(['-loop','1','-framerate','25','-i',base,'-ss',raw_start,'-i',RAW,'-filter_complex',filt,'-map','[out]','-map','1:a','-af','loudnorm=I=-18:TP=-1.5:LRA=11,apad',*common,out])
 timeline.append({'start':round(clock,3),'duration':round(d,3),'画面':name,'原片起点':raw_start,'配音':str(audio.relative_to(R)) if audio else '现场原声' if name=='dialog' else '无'})
 parts.append(out);clock+=d
 print(f'{idx:02d} {name} {d:.2f}s',flush=True)
def narration(i,name):add(name,R/'语音与字幕'/f'{i:02d}_{name}.mp3')
def main():
 global clock
 for i,n in enumerate(['home','permission','intro'],1):narration(i,n)
 # 删除真实录屏的长等待，交流保持原速，各节选原片时间可追溯。
 clips=[(7.4,5.85),(38.25,30.0),(104.7,33.75)]
 spoken=[
  (7.65,10.22,'你好，我最近面临了一个困难。'),(10.84,12.95,'我在想要考研还是直接就业。'),
  (38.45,41.3,'考研还是就业，这两条路会带来'),(41.3,45.0,'很不一样的生活节奏，确实值得认真想清楚。'),
  (45.86,48.7,'先不急着判断哪个更好，我想知道，'),(48.7,51.2,'现在最卡住你的是哪一种：'),(51.2,54.8,'是对两条路各自意味着什么还不够清楚，'),(54.8,59.1,'还是心里大致有数，但很怕选错、承担不了后果？'),
  (60.21,63.2,'我觉得如果我直接就业的话，'),(63.2,65.5,'我脱离学校这座象牙塔，'),(65.5,68.0,'我会不会无法面对外面的社会？'),
  (104.93,108.3,'听起来，你担心的不是选哪条路，'),(108.3,111.6,'而是自己能不能应付离开学校之后的生活，'),(111.6,113.7,'这个不确定让人心里没底。'),
  (114.57,117.5,'我想把这份担心说得更具体一点，'),(117.5,121.02,'你想象中的“无法面对”，最可能是哪一类场景？'),
  (121.66,124.3,'比如是工作和人际上的事处理不来，'),(124.3,127.0,'是没人再给你安排节奏，'),(127.0,129.58,'还是怕自己做错决定没法回头？'),
  (130.62,133.3,'我担心就我自己独立面对的话，'),(133.3,136.2,'没有人像老师一样带领我，'),(137.18,138.15,'我不知道该怎么办。')]
 for st,d in clips:
  offset=clock
  add('dialog',raw_start=st,length=d)
  subs.extend((offset+a-st,offset+min(b,st+d)-st,t) for a,b,t in spoken if st<=a<st+d)
 narration(4,'fusion');narration(5,'stages')
 # 原片末尾的编辑到保存过程，以静音画面配独立讲解，不改变对话原声。
 audio=R/'语音与字幕/06_record.mp3';d=duration(audio)+0.8
 # 记录段以真实操作连续节选展示，语音另行替换。
 before=clock;add('record',raw_start=375.35-d,length=d)
 rawpart=parts[-1];newpart=BUILD/'record_voiced.mp4'
 run(['-i',rawpart,'-i',audio,'-map','0:v','-map','1:a','-c:v','copy','-af','loudnorm=I=-18:TP=-1.5:LRA=11,apad','-c:a','aac','-b:a','192k','-ar','48000','-ac','2','-t',d,newpart]);parts[-1]=newpart
 timeline[-1]['配音']=str(audio.relative_to(R))
 for b in json.loads(audio.with_suffix('.json').read_text(encoding='utf-8')):
  pieces=re.findall('.{1,24}',b['text']);total=len(b['text']);p=0
  for c in pieces:
   a=b['start']+(b['end']-b['start'])*p/total;p+=len(c);e=b['start']+(b['end']-b['start'])*p/total;subs.append((before+a,before+e,c))
 narration(7,'growth')
 narration(8,'support');narration(9,'ending')
 subs.sort();srt='\n\n'.join(f'{i+1}\n{stamp(a)} --> {stamp(b)}\n{t}' for i,(a,b,t) in enumerate(subs))
 (R/'语音与字幕/成片字幕.srt').write_text(srt,encoding='utf-8')
 header='''[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Microsoft YaHei,32,&H00362F38,&H00362F38,&H00F4F6F8,&H00F4F6F8,0,0,0,0,100,100,0,0,3,3,0,2,80,80,22,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
'''
 (R/'captions.ass').write_text(header+'\n'.join(f'Dialogue: 0,{ass_stamp(a)},{ass_stamp(b)},Default,,0,0,0,,{t}' for a,b,t in subs),encoding='utf-8-sig')
 shutil.copy2(R/'captions.ass',R/'语音与字幕/成片字幕.ass')
 (R/'时间线.json').write_text(json.dumps({'时长':clock,'片段':timeline},ensure_ascii=False,indent=2),encoding='utf-8')
 (BUILD/'concat.txt').write_text('\n'.join("file '"+p.as_posix()+"'" for p in parts),encoding='utf-8')
 run(['-f','concat','-safe','0','-i',BUILD/'concat.txt','-c','copy',BUILD/'joined.mp4'])
 final=R.parent/'心澄_AIC演示_Unseen版.mp4'
 run(['-i',BUILD/'joined.mp4','-vf','subtitles=captions.ass','-c:v','libx264','-preset','fast','-crf','19','-threads','6','-c:a','copy','-movflags','+faststart',final])
 print(f'完成 {clock:.2f}s {final}',flush=True)
if __name__=='__main__':main()

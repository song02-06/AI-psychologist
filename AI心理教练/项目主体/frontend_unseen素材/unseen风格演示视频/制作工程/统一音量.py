from  pathlib import Path
import subprocess
R=Path(__file__).resolve().parent;B=R/'中间片段'
def run(a):subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y',*map(str,a)],cwd=R,check=True)
parts=[]
for i in range(12):
 src=B/('record_voiced.mp4' if i==8 else f'{i:02d}.mp4');out=B/f'level_{i:02d}.mp4'
 run(['-i',src,'-map','0:v','-map','0:a','-c:v','copy','-af','loudnorm=I=-18:TP=-1.5:LRA=11','-ar','48000','-c:a','aac','-b:a','192k',out]);parts.append(out)
(B/'leveled.txt').write_text('\n'.join("file '"+p.as_posix()+"'" for p in parts),encoding='utf-8')
run(['-f','concat','-safe','0','-i',B/'leveled.txt','-c','copy',B/'leveled.mp4'])
run(['-i',B/'leveled.mp4','-vf','subtitles=captions.ass','-c:v','libx264','-preset','fast','-crf','19','-threads','6','-c:a','copy','-movflags','+faststart',R.parent/'心澄_AIC演示_Unseen版.mp4'])
print('音量统一完成',flush=True)

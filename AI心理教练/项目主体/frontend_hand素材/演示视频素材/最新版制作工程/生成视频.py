from pathlib import Path
import json,subprocess,tempfile,shutil

ROOT=Path(__file__).resolve().parent
FINAL=ROOT.parent.parent/'演示视频/项目演示.mp4'

def run(args,cwd=None):
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y',*map(str,args)],cwd=cwd,check=True)

def main():
    plan=json.loads((ROOT/'时间线.json').read_text(encoding='utf-8'))
    with tempfile.TemporaryDirectory(prefix='video-build-') as temp:
        build=Path(temp);parts=[]
        for chapter,shots in plan['shots'].items():
            for j,(name,duration) in enumerate(shots):
                out=build/f'{chapter}-{j}.mp4'
                run(['-loop','1','-framerate','25','-i',ROOT/'画面'/f'{name}.png','-t',duration,'-an','-c:v','libx264','-tune','stillimage','-preset','veryfast','-crf','19','-pix_fmt','yuv420p','-threads','4',out]);parts.append(out)
            if chapter=='3':parts.extend(ROOT/'原始录像'/p for p in plan['raw_clips'])
            print(f'Chapter {chapter} ready',flush=True)
        entries=build/'concat.txt'
        entries.write_text('\n'.join("file '"+str(p).replace('\\','/')+"'" for p in parts),encoding='utf-8')
        silent=build/'silent.mp4'
        run(['-f','concat','-safe','0','-i',entries,'-c','copy',silent])
        shutil.copy2(ROOT/'语音与字幕/成片字幕.ass',build/'captions.ass')
        output=build/'final.mp4'
        run(['-i',silent,'-i',ROOT/'语音与字幕/成片音轨.m4a','-map','0:v','-map','1:a','-vf','subtitles=captions.ass','-c:v','libx264','-preset','fast','-crf','20','-pix_fmt','yuv420p','-threads','6','-c:a','copy','-t',plan['duration'],'-movflags','+faststart',output],cwd=build)
        run(['-i',output,'-f','null','-'])
        shutil.copy2(output,FINAL)
    print(f'Finished: {FINAL}',flush=True)

if __name__=='__main__':main()

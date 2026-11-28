# 心澄素材生成记录

使用内置 `image_gen` 生图工具，共生成 14 张独立素材：Logo、透明趴姿小猫、六种情绪表情、六种成长徽章。每张生成时均指定 `transparent_background: true`。原始 PNG 保存于本目录 `原图/`，网页发布图采用等比例缩小和格式优化，保留生成的 Alpha 通道。未用代码伪造插画或抠除小猫的黑色主体。

Logo 与小猫发布于 `../demo/assets/unseen/xincheng-logo.png`、`companion-rest.png`；表情和徽章保留原 `../demo/assets/mood-*.webp`、`badge-*.webp` 资源名称，确保原情绪分类、记录和徽章逻辑继续使用同一接口。原项目目录与素材库母版不变。

以下为最终生成提示词。六种表情以共同模板加对应参数构成；五个主题徽章以共同前缀加独立主题构成。

## Logo

Use case: logo-brand. Create ONE finished minimal symbol logo for a serene Chinese emotional wellness app named 心澄. Symbol only, no lettering. A refined abstract heart merging with a still mountain and a single ripple of clear water, balanced continuous sculptural silhouette, flat muted dusty mauve #886877, subtle warm porcelain negative space, exceptionally legible at 32px. No leaves, no sprouts, no badge enclosure, no gradients, no shadow, no texture, no hand drawn strokes. Centered large mark, transparent background, compact square composition.

## 透明趴姿小猫

参考图：`创新升级/素材库3.0/小猫/小猫坐.png`。

Use case: style-transfer. Reference image: existing companion black kitten identity. Create an elegant refined matte 3D charcoal-black kitten lying belly down along an invisible horizontal panel edge, head resting on its two front paws which drape slightly over the edge, tail curled alongside body. Preserve black fur, muted pink inner ears, small burgundy collar and tiny brushed gold bell. Relaxed sleepy half-closed warm amber eyes. Soft sculptural fur, restrained natural proportions, tranquil premium ceramic-like animation-film rendering, no thick ink outlines, no sticker border, no hearts, no props or ground or furniture. Entire cat fully visible including tail, wide horizontal silhouette occupying canvas with modest margin. Genuine transparent background, no white rectangle. Intended to rest naturally on top edge of a login card or dialogue panel.

## 六种情绪表情

共同模板：

Use case: stylized-concept. ONE standalone UI emotion icon for serene wellness app 心澄: {expression}. A small round matte porcelain pebble face in {color}, soft very pale material, very simple dark warm grey facial features, front view, subtle 3D studio lighting, premium quiet Japanese ceramic aesthetic, circular face fills 80 percent of square canvas. Designed recognizable at 32px. No sketch lines, no ink outlines, no hands, no text, no decorative symbols, no sticker border, no cast shadow outside object. Genuine transparent background. One face only.

| 文件 | expression | color |
| --- | --- | --- |
| mood-calm.png | calm, relaxed small neutral mouth and gently open eyes | sage grey |
| mood-happy.png | happy, tiny serene smile and gently crescent eyes, understated joy | muted peach |
| mood-anxious.png | anxious, slightly raised inner brows and small uncertain mouth, compassionate subtle expression | muted warm sand |
| mood-low.png | low mood, gently downturned eyes and small downturned mouth, dignified sadness without tears | dusty lavender |
| mood-irritable.png | irritable, mildly furrowed brows and a straight tiny mouth, restrained frustration without flames | muted terracotta |
| mood-other.png | reflective, open neutral eyes, small off-center mouth, thoughtful ambiguous expression | warm taupe |

## 五个主题徽章

共同前缀：

Use case: stylized-concept. ONE standalone UI achievement badge for serene wellness app 心澄. A small refined matte ivory porcelain object with muted dusty rose and tiny brushed champagne gold accent, soft 3D studio light, premium quiet sculptural aesthetic, centered front view, compact square canvas with 15 percent margin. Transparent background, no ground, no shadow outside object, no outline, no sketch, no sticker border, no text, no ribbons.

每个前缀后分别追加：

- badge-first-journal.png: A tiny open diary with one delicately embossed flower on its ivory pages. Represents first journal.
- badge-first-chat.png: Two small softly rounded overlapping porcelain speech bubbles, with one tiny heart shaped indentation. Represents first conversation.
- badge-streak-7.png: A minimal small porcelain branch with exactly seven rounded leaves. Represents seven day consistency.
- badge-first-coach.png: Two smooth upright small porcelain pebbles leaning gently toward one another on one shared small base, quiet human companionship. Represents first coach.
- badge-night.png: One matte ivory crescent moon cradling a tiny dusty rose round star. Represents nighttime reflection.

## 坚持 30 天花朵徽章

Use case: stylized-concept. ONE premium understated achievement badge icon for serene wellness app 心澄. A small matte ivory porcelain medallion with a softly embossed five-petal flower, a tiny brushed champagne-gold center and muted dusty pink sculptural petals. Calm, minimal, refined three dimensional ceramic, front view, clean readable at 40px. No ribbons, no stars, no trophies, no lettering, no hand drawn outline, no sticker border, no enclosing square, no background or ground. Genuine transparent background.

## 接入说明

六种表情标签与数据对应关系保留。徽章仍保留原名称和解锁条件。旧版静态小苗装饰、示例头像图案与五维自评小图标改用这组瓷质素材和小猫；不替换真实用户头像、文章配图或原男女角色播放器。箭头与勾选使用项目已安装的 Phosphor 图标，不再使用手绘箭头贴图。


## 猫咪动作衍生（第二轮）

新增 7 张独立透明插图，继续使用内置 image_gen 工具，以原图/companion-rest.png 为角色与材质参考。完整最终提示词见同目录《猫咪动作提示词.json》。原始生成文件保存在原图/cat-*.png，等比例优化后的网页副本保存在 ../demo/assets/unseen/cat-*.webp。

- cat-restful：蜷缩休息，搭配安静主题文章。
- cat-reading：读书，搭配学习主题文章。
- cat-companions：两只猫相伴，搭配关系主题文章。
- cat-stretching：舒展身体，搭配自我成长主题文章。
- cat-attentive：安静倾听，搭配支持、求助主题文章；不以表情自动判定危机。
- cat-writing：写日记，搭配记录与教练故事主题文章。
- cat-tea：捧杯休息，搭配轻松阅读与教练示例插图。

页面不重新增加标题右上角的装饰堆叠。猫咪出现在文章列表原有插图位和教练原有本地示例图位；自我教练页移除趴姿猫装饰，登录与注册页继续保留原趴姿猫。


## 非动物静物补充

使用内置 image_gen 工具新增四张独立透明插图：still-tea（茶具）、still-books（书籍与笔）、still-plant（植物）、still-chairs（双椅）。完整最终提示词见《静物插图提示词.json》。原始 PNG 位于本目录原图/still-*.png，网页发布副本位于 ../demo/assets/unseen/still-*.webp。

科普中心七个列表插图位采用四幅静物与三幅猫咪交替搭配；真人教练六个示例卡片保留三幅猫咪，另外使用茶具、双椅与植物。保持原图位与 contain 展示方式，不增加额外装饰层。网页发布副本仅作等比例缩小与格式优化，保留透明通道。


## 首页山景重制

使用内置 image_gen 工具参考用户提供的雾粉山景截图与原山景，生成两个独立构图。实际输出横版为 1672×941，竖版为 941×1672；原图位于原图/mountains-desktop-hd.png 和 mountains-mobile-hd.png。发布到 ../demo/assets/unseen/ 同名无损 WebP，保留原生像素，不再使用约 17KB 的旧首页 WebP。完整最终提示词与实际输出尺寸见《首页山景提示词.json》。首页标语采用“心有回响，慢慢澄明。”，保留原有简洁导航、服务入口和留白要求。

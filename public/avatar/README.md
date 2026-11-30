# 李大霄卡通头像素材

基于参考照片生成的 Q 版卡通头像草稿，待选定后用于站点头像 / favicon。
所有 PNG 为高清原图（1536×1536；半身两张 1330×1773），上线前需压缩并导出小尺寸版本。

## 目录与文件

### closeup/ — 近景特写（面部为主，1:1）
| 文件 | 说明 |
| --- | --- |
| `lidaxiao-closeup-a.png` | 正面微笑 |
| `lidaxiao-closeup-b.png` | 微侧、讲解神态 |

### bust/ — 中景胸像（头肩到胸口，带领夹麦，1:1）
| 文件 | 说明 |
| --- | --- |
| `lidaxiao-bust-a.png` | 标准正面（⚠️ 带胡茬，定稿需去除） |
| `lidaxiao-bust-b.png` | 抬手讲解手势 |

### halfbody/ — 远景半身（到腰部，3:4）
| 文件 | 说明 |
| --- | --- |
| `lidaxiao-halfbody-a.png` | 双手交叠于身前 |
| `lidaxiao-halfbody-b.png` | 抬手强调手势（⚠️ 带胡茬，定稿需去除） |

### pixel/ — 像素版本（1:1）
| 文件 | 说明 |
| --- | --- |
| `lidaxiao-pixel-bust.png` | 16-bit 胸像 |
| `lidaxiao-pixel-closeup.png` | 16-bit 大头特写 |
| `lidaxiao-pixel-halfbody.png` | 8-bit 大颗粒半身 |

### icon/ — 图标版本（1:1）
| 文件 | 说明 |
| --- | --- |
| `lidaxiao-icon-badge-circle.png` | 深底金边圆形徽章 |
| `lidaxiao-icon-rounded-dark.png` | 深底圆角方（favicon 风；⚠️ 眼镜偏黑粗框、领带偏粉紫，定稿需统一） |
| `lidaxiao-icon-silhouette.png` | 极简剪影（适合 16–32px） |
| `lidaxiao-icon-circle-light.png` | 白底圆形头像 |

### icon/ — 浏览器 tab favicon（像素风圆角位图）
由 `pixel/lidaxiao-pixel-closeup.png` 裁出头肩构图（露出西装肩部），加圆角透明遮罩后区域平均降采样。
| 文件 | 说明 |
| --- | --- |
| `favicon-pixel-16.png` / `-32.png` / `-48.png` / `-64.png` / `-96.png` / `-128.png` | 六档原生像素网格位图，圆角方形、透明底 |
| `rounded-src.png` | 1340×1340 高分辨率圆角母版，重导其他尺寸的源图 |
| `preview-pixel.png` | 六档放大并排预览（叠深灰底以显示透明圆角） |

## 统一人设特征（定稿基准）
- 50–60 岁，纯黑偏分短发、发际线略高、鬓角不白
- 金属细框眼镜，方圆脸，少量笑纹/法令纹，亲和微笑
- 深蓝西装、白衬衫、深色斜条纹领带
- 右领（观众视角）黑色方形无线领夹麦，带小绿灯
- 配色沿用站点 favicon：深底 `#0b0f14`、金 `#d4a017`、红 `#f5222d`

## 待办
- [ ] 选定定稿版本，去除胡茬、统一眼镜框型与领带配色
- [ ] 压缩导出 web 尺寸（头像 256/128px），必要时导透明底
- [ ] favicon 定稿后接入：现四页引用 `/favicon.svg`，需改为引用像素 PNG（16/32 兜底，可加 48/64/96/128），或内嵌 PNG 的 SVG 包装
- [ ] 接入站点头部头像

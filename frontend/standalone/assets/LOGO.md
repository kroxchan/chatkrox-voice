# chatkrox 标志（aperture）

![aperture](logo-preview.png)

## 设计

一个实心圆，右侧被一道垂直切口切平，圆心偏右再挖掉一个小圆——三个基本几何运算得到全部形状：

```
disc(r = 0.335, 居中)
  − rect(x ≥ 0.5)          垂直切面
  − circle(r = 0.155)      核心凹口
```

没有渐变、没有描边、没有多个色相。底色是 `#18181c → #070708` 的近似黑，字形是 `#f7fafb` 的近白，两者对比度足够在任何背景下成立。纯白形状从 1024 px 缩到 **16 px 仍然可辨**。

## 文件

| 文件 | 用途 |
|---|---|
| `logo.svg` | 矢量源文件（1.5 KB），可用任意尺寸渲染 |
| `logo-1024.png` | 高清母版 |
| `logo-512.png` / `logo-192.png` | PWA / Android |
| `logo-180.png` | iOS 添加到主屏幕 |
| `logo-64.png` | 页头 / 导航栏 |
| `favicon-32.png` / `favicon-16.png` / `favicon.ico` | 浏览器标签页 |
| `logo-on-light.png` | 浅色背景版本（文档、GitHub 社交预览） |
| `logo-preview.png` | 尺寸阶梯对照图 |

## 许可

**CC0 1.0 通用（公共领域贡献）**

这套方案是公开的，标志同样。你可以自由复制、修改、分发、商用，**不需要署名，也不需要询问**。想换成自己的颜色或比例，直接改 `logo.svg` 里的两个椭圆半径和切口位置即可，几何关系只有三个数字。

如果你只是想要一个能用的图标，这几个文件拿走就能用：

```html
<link rel="icon" href="logo.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="logo-180.png">
```

```json
{ "icons": [
  { "src": "logo-192.png", "sizes": "192x192", "type": "image/png" },
  { "src": "logo-512.png", "sizes": "512x512", "type": "image/png" }
] }
```

"""binfont 加载器 —— 管住字模缓冲的生命周期。

## 为什么需要单独一个模块

`lv.binfont_create_from_buffer(buf, len)` **不拷贝数据**，LVGL 只在
`lv_font_t` 里存一个指针指向 `buf`。如果 `buf` 是函数里的局部变量，
函数一返回 Python 侧就没有引用了，GC 下一次运行就把那块内存还给堆，
字模指针立刻变成野指针。

症状：花屏、乱码、个别字符变成随机图形，或者直接 Load access fault
（取决于被复用的内存里是什么）。更麻烦的是它**要等 GC 才触发**，
所以经常「刚启动正常、跑几十秒才出问题」，用单步调试几乎复现不了。

把「读文件 + 创建 + 持有引用」放在模块级 dict 里，引用生命周期就等于
解释器生命周期，不会因为调用方改写局部变量而出事。

## 用法

    import font
    f = font.load("/fonts/num64.bin", fallback=lv.font_montserrat_24)
    label.set_style_text_font(f, 0)

    font.name("/fonts/num64.bin", "fallback")   # 实际用上的名字，打日志用
    font.deinit("/fonts/num64.bin")             # 显式卸载
"""

# path -> (buf, obj)
# buf 必须和 obj 存在一起：GC 只认 Python 侧引用，LVGL 的 C 侧指针不算。
_loaded = {}


def load(path, fallback=None):
    """加载 binfont；文件缺失或解析失败时返回 fallback（可为 None）。"""
    hit = _loaded.get(path)
    if hit is not None:
        return hit[1]
    try:
        import lvgl as lv

        with open(path, "rb") as f:
            buf = f.read()
        if not buf:
            raise OSError("empty file")
        obj = lv.binfont_create_from_buffer(buf, len(buf))
    except Exception as e:
        print("[font] %s unavailable (%s)" % (path, e))
        return fallback
    # buf 与 obj 一起存，缺一不可
    _loaded[path] = (buf, obj)
    print("[font] %s loaded %d bytes" % (path, len(buf)))
    return obj


def name(path, fallback="fallback"):
    """返回该路径实际用上的名字，未加载时返回 fallback（给日志用）。"""
    return path if path in _loaded else fallback


def deinit(path=None):
    """卸载字体。path 为 None 时卸载全部。

    先销毁 LVGL 侧对象再丢引用：直接把 buf 丢掉而让 C 侧 font 还活着，
    下次它读字模就是读已释放内存。老版本绑定没有 binfont_destroy 时
    退化为只丢引用（泄漏一个 lv_font_t，但不会野指针）。
    """
    keys = list(_loaded) if path is None else [path]
    for k in keys:
        hit = _loaded.pop(k, None)
        if hit is None:
            continue
        try:
            import lvgl as lv

            destroy = getattr(lv, "binfont_destroy", None)
            if destroy is not None:
                destroy(hit[1])
        except Exception:
            pass

# -*- coding: utf-8 -*-
"""unioncatalog：两套 SKOS 主题词表的联合检索目录构建。

在 Skosify 完成标签核验（S13/S14）之后，按同屏配置处理 prefLabel 撞名：
仅允许用概念所属词表内真实可追的 skos:broader 上位路径加限定，
钉死的显示词不改，不同屏的同名不改，原正词降级为 altLabel 继续可检索。
"""

from .normalize import search_key
from .gate import run_skosify_gate, load_concepts, Concept, load_screens_config
from .catalog import (
    ScreenPlan,
    build_screens,
    resolve_screen,
)

__all__ = [
    'search_key',
    'run_skosify_gate',
    'load_concepts',
    'load_screens_config',
    'Concept',
    'ScreenPlan',
    'build_screens',
    'resolve_screen',
]

"""全站上下文：导航「只指向真实存在的板块」需要的数据存在性事实。

计数走每次请求一次的廉价查询；首页等投影页的缓存与此无关（投影按数据集
版本缓存，导航开关只看「有没有已发布观点」）。
"""


def site_flags(request):
    from apps.agent.models import Run
    from apps.claims.pipeline import published_claims
    from apps.kb.services import corpus as corpus_scope
    from apps.kb.services import glossary

    # 语料版本指纹一次请求只取一次：has_corpus 与词条索引共用（fan-corpus-pages）
    version = corpus_scope.corpus_version()
    return {
        "has_calls": published_claims().exists(),
        # 导航「只指向真实存在的板块」：没有已发布的示例就不出现入口
        "has_showcase": Run.objects.filter(is_showcase=True).exists(),
        # 语料已入库才有搜索、口播与名场面
        "has_corpus": version[0] > 0,
        "has_terms": glossary.glossary(version).size > 0,
    }

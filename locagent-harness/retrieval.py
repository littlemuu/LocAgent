from functools import cached_property
import json
import re
from types import SimpleNamespace

from bindings import HOME, source_snapshot
from locagent_e2e.baseline import CurrentRetriever
from experiments.retrieval_evidence_v6.retriever import rank_candidates


PRELOCALIZE_FILES = 5


class Locator:
    def __init__(self, task, box, scratch, *, phase1_smoke=False):
        self.phase1_smoke = phase1_smoke
        self.task = task
        self.box = box
        self.root = scratch / "source"

    @cached_property
    def engine(self):
        return CurrentRetriever(source_snapshot(self.box.source_archive(), self.root))

    def localize(self, issue, *, opening=False):
        engine = self.engine
        rows, _ = rank_candidates(issue, engine.nodes, engine.lexical(issue), engine.searchable)
        if opening:
            if self.phase1_smoke:
                raise ValueError("Opening retrieval requires frozen BM25")
            files = {}
            for row in rows:
                path, _, symbol = row["id"].partition(":")
                node = engine.nodes[row["id"]]
                if path not in files:
                    files[path] = dict(path=path, symbol=symbol or None, start=node.get("start_line") or 1,
                                       end=node.get("end_line") or len(node["code"].splitlines()))
                if len(files) == PRELOCALIZE_FILES:
                    break
            return list(files.values())
        return {"method": "B candidate ranking", "entities": rows,
                "files": list(dict.fromkeys(row["id"].partition(":")[0] for row in rows))}

    def get_symbol(self, name_or_path):
        nodes = self.engine.nodes
        matches = [name_or_path] if name_or_path in nodes else [
            key for key in nodes if ":" in key and key.partition(":")[2] == name_or_path]
        if len(matches) != 1:
            return {"matches": matches[:20], "total": len(matches)}
        key = matches[0]
        node = nodes[key]
        if "code" not in node:
            raise ValueError("Expected file or symbol")
        return {"id": key, "start": node.get("start_line", 1),
                "end": node.get("end_line", len(node["code"].splitlines())), "source": node["code"]}

    def retrieve(self, query):
        # GraphModuleRetriever consumes positive ranked nodes, not BM25 magnitudes.
        return [SimpleNamespace(text=node, score=1) for node in self.engine.lexical(query)]

    @property
    def stemmer(self):
        return self.engine.stemmer

    @cached_property
    def hybrid(self):
        from locagent_service.config import Settings
        from locagent_service.rag_http import _cached
        from locagent_service.rag_offline import SearchConfig
        from locagent_service.rag_postgres import BuildSpec, PgVectorStore, module_retriever

        index_id = self.index_id
        if not re.fullmatch("[a-f0-9]{64}", index_id):
            raise ValueError("Invalid cache digest")
        nodes = self.engine.nodes
        version, chunks, _, provider = _cached(SimpleNamespace(index_id=index_id),
                                               self.task, self.root, nodes)
        return module_retriever(self, config=SearchConfig("hybrid", "error", 20),
                                enabled=True, store=PgVectorStore(Settings.from_env(), enabled=True),
                                spec=BuildSpec(version, provider.dimensions, chunks),
                                provider=provider, graph_nodes=nodes)

    @cached_property
    def index_id(self):
        path = HOME / "indexes.json"
        if path.exists():
            return json.loads(path.read_text()).get(self.task["instance_id"])
        return None

    def search_code(self, query, k=5):
        if type(k) is not int or not 1 <= k <= 20:
            raise ValueError("Expected k in 1..20")
        if not self.phase1_smoke:
            return {"method": "bm25", "entities": self.engine.lexical(query)[:k]}
        if self.index_id is None:
            return {"method": "bm25", "reason": "no pinned pgvector index configured",
                    "entities": self.engine.lexical(query)[:k]}
        return {"method": "bm25+pgvector+rrf", "entities": [hit.text for hit in self.hybrid.retrieve(query)[:k]]}

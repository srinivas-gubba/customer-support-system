import re
from dataclasses import dataclass
from pathlib import Path

from .schemas import Citation

TOKEN = re.compile(r"[a-z0-9]+")
STOP = set("a an are can do does for how i in is it me my of on the to was what when where why will with you your".split())


@dataclass(frozen=True)
class Article:
    citation: Citation
    summary: str
    tags: frozenset[str]
    words: frozenset[str]


def tokens(value):
    return set(TOKEN.findall(value.lower())) - STOP


class Knowledge:
    def __init__(self, directory, shop_name):
        root = Path(directory)
        self.articles = {}
        for path in sorted(root.glob("*/*.md")):
            if path.parent.name in {"legal", "templates", "escalation", "_eval"}:
                continue
            content = path.read_text(encoding="utf-8")
            header = re.match(r"^---\s*\n(.*?)\n---\s*\n", content, re.S)
            if not header:
                continue
            fields = dict(line.split(": ", 1) for line in header[1].splitlines() if ": " in line)
            policy_id = fields.get("policy_id")
            summary = re.search(r"\*\*Summary\.\*\*\s*(.*?)(?=\n\s*\n|\Z)", content, re.S)
            if not policy_id or not summary:
                continue
            title = fields["title"].strip('"')
            body = " ".join(summary[1].split()).replace("{{STORE_NAME}}", shop_name)
            self.articles[policy_id] = Article(
                Citation(policy_id=policy_id, title=title, path=path.relative_to(root).as_posix()),
                body, frozenset(tokens(title + " " + fields.get("tags", ""))), frozenset(tokens(body)),
            )
        if not self.articles:
            raise ValueError("No knowledge articles were indexed")

    def search(self, question, policy_ids=()):
        if policy_ids:
            return [self.articles[key] for key in policy_ids if key in self.articles]
        terms = tokens(question)

        def score(article):
            return 3 * len(terms & article.tags) + len(terms & article.words)

        return sorted((article for article in self.articles.values() if score(article)),
                      key=score, reverse=True)[:2]

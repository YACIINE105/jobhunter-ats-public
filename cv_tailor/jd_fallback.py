"""Deterministic (zero-LLM) job description extractor for fallback and public ATS mode.

Uses only the Python standard library plus ``cv_tailor.models`` and
``jh_core.posting_guard``. Produces a structured ``JDData`` instance suitable for
``cv_tailor.ats_score.score(..., use_llm=False)`` and
``cv_tailor.ats_score.classify_jd_requirement_tiers(jd)``.
"""
from __future__ import annotations

import html
import re
from typing import Iterable

from cv_tailor.models import JDData
from jh_core.posting_guard import sanitize_posting_text

__all__ = ["fallback_extract_jd"]

# --------------------------------------------------------------------------- HTML / text cleanup
_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|li|ul|ol|br|hr|h[1-6]|section|article|header|footer|tr|td|th)\b[^>]*>",
    re.I,
)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•●▪◦‣–—]|\d+[.)])\s+")

# --------------------------------------------------------------------------- Header / metadata
_TITLE_LABEL_RE = re.compile(r"^(?:job\s+title|title|role|position)\s*[:\-]\s*(.+)$", re.I)
_COMPANY_LABEL_RE = re.compile(r"^(?:company|organization|employer|hiring\s+company)\s*[:\-]\s*(.+)$", re.I)
_LOCATION_LABEL_RE = re.compile(r"^(?:location|work\s+location|office|based\s+in|workplace)\s*[:\-]\s*(.+)$", re.I)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_ROLE_HINT_RE = re.compile(
    r"\b(?:engineer|developer|architect|scientist|analyst|manager|director|lead|principal|staff|"
    r"designer|researcher|specialist|consultant|administrator|coordinator|intern|trainee|"
    r"devops|sre|qa|tester|product|program|project|data|ml|ai|backend|frontend|fullstack|"
    r"full-stack|software|systems|security|cloud|platform|mobile|ios|android|tech|technical|"
    r"accountant|recruiter|marketer|strategist|writer|editor|counsel|lawyer|nurse|officer)\b",
    re.I,
)
_NON_TITLE_HEADER_RE = re.compile(
    r"^(?:about\s+(?:us|the\s+role|the\s+company|the\s+team)|job\s+description|overview|"
    r"summary|company\s+overview|who\s+we\s+are|what\s+we\s+do|we\s+are\s+looking|"
    r"why\s+this\s+role\s+exists|what\s+you(?:'ll|’ll|\s+will)\s+(?:do|work\s+on|build|own|bring)|"
    r"(?:key\s+)?responsibilities|(?:(?:minimum|basic|required|preferred)\s+)?qualifications?|"
    r"requirements?|nice[\s-]?to[\s-]?haves?|preferred|logistics|"
    r"join\s+us|equal\s+opportunity|benefits|perks|compensation|salary|location|company)\b",
    re.I,
)
_REQ_SENTENCE_RE = re.compile(
    r"^(?:at\s+least\b|minimum\b|min\.?\s+\d|experience\b|understanding\s+of\b|"
    r"knowledge\s+of\b|familiarity\s+with\b|proficiency\s+in\b|ability\s+to\b|"
    r"proven\s+(?:experience|track\s+record|ability)\b|hands[\s-]on\s+experience\b|"
    r"strong\s+(?:experience|knowledge|skills|understanding|background|communication)\b|"
    r"must\s+have\b|currently\s+pursuing\b|enrolled\s+in\b)",
    re.I,
)
_PROSE_ROLE_RE = re.compile(
    r"\b(?i:(?:we\s+are|we['’]?re)\s+(?:currently\s+)?(?:seeking|looking\s+for|hiring|recruiting)|"
    r"seeking|looking\s+for|hiring|recruiting)\s+"
    r"(?i:(?:an?|the)\s+)?"
    r"(?i:(?:(?:experienced|talented|passionate|motivated|driven|curious|skilled|strong)\s+){0,2})"
    r"(?P<role>(?:[A-Z][A-Za-z0-9/&#+-]*(?:\s+(?:[A-Z0-9][A-Za-z0-9/&#+-]*|(?i:of|in|for|&|and))){0,5}\s+)?"
    r"(?:Engineering\s+Intern|Engineer|Intern|Developer|Scientist|Architect|Analyst|"
    r"Manager|Lead|Specialist|Researcher|Designer|Consultant)"
    r"(?:\s+(?i:of)\s+[A-Z][A-Za-z0-9/&#+-]*(?:\s+(?:[A-Z0-9][A-Za-z0-9/&#+-]*|(?i:&|and))){0,2})?)"
    r"(?=\s+(?i:to|who|with|for|in|at|on|that|will|skilled|experienced|familiar|proficient|fluent)\b|\s+[-–—|]|[,.;:!?\n)]|$)"
)
_HEADER_AT_RE = re.compile(r"^(?P<title>.{3,80}?)\s+(?:at|@)\s+(?P<company>[A-Z][A-Za-z0-9&.,'\- ]{1,60})$")
_HEADER_SEP_RE = re.compile(r"^(?P<left>.{2,75}?)\s*(?:\||—|–|\s-\s)\s*(?P<right>.{2,75})$")
_INLINE_COMPANY_RE = re.compile(
    r"\b(?:join|at)\s+([A-Z][A-Za-z0-9&.'\-]+(?:\s+[A-Z][A-Za-z0-9&.'\-]+){0,3})(?:\s*,|\s+as\s+a|\s+is\s+(?:hiring|looking|seeking))",
)
_LOCATION_MODE_RE = re.compile(
    r"\b((?:fully\s+|100%\s+)?(?:remote|hybrid|on[\s-]?site|in[\s-]?office)"
    r"(?:\s*[-–—(/,]\s*[A-Za-z][A-Za-z .,'/\-]{1,40}\)?)?)",
    re.I,
)

# --------------------------------------------------------------------------- Section classification
_MUST_HEADER_RE = re.compile(
    r"^(?:#{1,4}\s*)?(?:minimum\s+qualifications?|basic\s+qualifications?|required\s+qualifications?|"
    r"requirements?|qualifications?|must[\s-]?haves?|required\s+skills?|core\s+skills?|"
    r"technical\s+skills?|skills\s*(?:&|and)\s*experience|what\s+you(?:'ll|\s+will)?\s+bring|"
    r"what\s+we(?:'re|\s+are)\s+looking\s+for|who\s+you\s+are|your\s+profile|your\s+background|"
    r"you\s+have|essential\s+(?:skills|criteria|requirements?))\s*:?$",
    re.I,
)
_NICE_HEADER_RE = re.compile(
    r"^(?:#{1,4}\s*)?(?:nice[\s-]?to[\s-]?haves?|preferred\s+qualifications?|preferred\s+skills?|"
    r"preferred|bonus(?:\s+points?)?|plus(?:es)?|good\s+to\s+have|desired\s+(?:skills|qualifications?)|"
    r"optional|extra\s+credit|brownie\s+points|would\s+be\s+a\s+plus|ideally\s+you\s+have)\s*:?$",
    re.I,
)
_RESP_HEADER_RE = re.compile(
    r"^(?:#{1,4}\s*)?(?:responsibilities|key\s+responsibilities|what\s+you(?:'ll|\s+will)\s+(?:do|work\s+on|build|own)|"
    r"the\s+role|about\s+the\s+role|in\s+this\s+role|day[\s-]to[\s-]day|duties|your\s+impact|"
    r"role\s+overview|position\s+summary|what\s+you\s+will\s+be\s+doing)\s*:?$",
    re.I,
)
_OTHER_HEADER_RE = re.compile(
    r"^(?:#{1,4}\s*)?(?:about\s+(?:us|the\s+company|the\s+team)|who\s+we\s+are|benefits|perks|"
    r"what\s+we\s+offer|compensation|salary|how\s+to\s+apply|interview\s+process|"
    r"equal\s+opportunity|diversity|our\s+culture|why\s+join\s+us)\s*:?$",
    re.I,
)

_LINE_NICE_HINT_RE = re.compile(
    r"\b(?:nice\s+to\s+have|preferred|bonus|a\s+plus|an?\s+advantage|beneficial|optional|desirable|ideally)\b",
    re.I,
)
_LINE_MUST_HINT_RE = re.compile(
    r"\b(?:required|must\s+have|mandatory|essential|proficient\s+in|strong\s+(?:experience|knowledge|skills)|"
    r"hands[\s-]on\s+experience|proven\s+experience|deep\s+understanding|expertise\s+in)\b",
    re.I,
)

# --------------------------------------------------------------------------- Skill taxonomy
# Each entry: (canonical_name, regex_pattern_string, flags)
# Patterns use strict non-word boundaries so symbols like C++, C#, .NET, CI/CD match cleanly.
def _b(pat: str) -> str:
    return rf"(?<![A-Za-z0-9_+#.])(?:{pat})(?![A-Za-z0-9_+#])"


_SKILL_SPECS: tuple[tuple[str, str, int], ...] = (
    # Programming languages
    ("Python", _b(r"python(?:\s*3)?"), re.I),
    ("TypeScript", _b(r"typescript"), re.I),
    ("JavaScript", _b(r"javascript|ecmascript|es6\+?"), re.I),
    ("Java", _b(r"java(?!\s*script)"), re.I),
    ("C++", _b(r"c\+\+"), re.I),
    ("C#", _b(r"c#"), re.I),
    ("Go", r"(?<![A-Za-z0-9_])(?:golang|\bGo\b(?!\s+(?:to|beyond|above|further|through|back|out|on|for|ahead|fast|deep|live|from)\b)(?!-to-market))(?![A-Za-z0-9_])", 0),
    ("Rust", _b(r"rust(?:lang)?"), re.I),
    ("SQL", _b(r"sql|structured\s+query\s+language"), re.I),
    ("PL/SQL", _b(r"pl/sql|plsql"), re.I),
    ("T-SQL", _b(r"t-sql|tsql"), re.I),
    ("Kotlin", _b(r"kotlin"), re.I),
    ("Swift", _b(r"swift"), re.I),
    ("Scala", _b(r"scala"), re.I),
    ("Ruby", _b(r"ruby"), re.I),
    ("PHP", _b(r"php"), re.I),
    ("Dart", _b(r"dart"), re.I),
    ("Elixir", _b(r"elixir"), re.I),
    ("Julia", _b(r"julia"), re.I),
    ("MATLAB", _b(r"matlab"), re.I),
    ("Perl", _b(r"perl"), re.I),
    ("Bash", _b(r"bash"), re.I),
    ("Shell Scripting", _b(r"shell\s+script(?:ing|s)?|posix\s+shell"), re.I),
    ("PowerShell", _b(r"powershell"), re.I),
    ("HTML", _b(r"html5?"), re.I),
    ("CSS", _b(r"css3?"), re.I),
    ("Sass", _b(r"sass|scss"), re.I),
    ("GraphQL", _b(r"graphql"), re.I),
    # Case-sensitive short language tokens (R and C) with context guards
    ("R", r"(?:(?:Python|SQL|SAS|Stata|MATLAB|Julia|Scala)[/,\s]+(?:and\s+)?\bR\b|\bR\b\s*(?:,|/|\band\s+(?:Python|SQL|SAS)|\s+programming|\s+language|\s*\())(?!\s*&\s*D\b)", 0),
    ("C", r"(?:\bC\s*/\s*C\+\+|(?:C\+\+|Python|Rust|Java|Go|Assembly)[/,\s]+(?:and\s+)?\bC\b(?!\+|#|-)|\bC\b(?!\+|#|-)\s*(?:,|/)\s*(?:C\+\+|Rust|Python|Assembly|embedded))", 0),
    # Web / backend / mobile frameworks
    ("FastAPI", _b(r"fastapi|fast\s+api"), re.I),
    ("Django", _b(r"django"), re.I),
    ("Flask", _b(r"flask"), re.I),
    ("Node.js", _b(r"node\.?js"), re.I),
    ("Express.js", _b(r"express\.?js"), re.I),
    ("NestJS", _b(r"nestjs|nest\.?js"), re.I),
    ("React", _b(r"react(?:\.?js)?(?!\s+native)"), re.I),
    ("React Native", _b(r"react\s+native"), re.I),
    ("Next.js", _b(r"next\.?js"), re.I),
    ("Vue.js", _b(r"vue(?:\.?js)?"), re.I),
    ("Nuxt.js", _b(r"nuxt(?:\.?js)?"), re.I),
    ("Angular", _b(r"angular(?:js)?"), re.I),
    ("Svelte", _b(r"svelte(?:kit)?"), re.I),
    ("Tailwind CSS", _b(r"tailwind(?:\s*css)?"), re.I),
    ("Redux", _b(r"redux"), re.I),
    ("Spring Boot", _b(r"spring\s+boot"), re.I),
    ("Spring", _b(r"spring\s+framework"), re.I),
    (".NET", r"(?<![A-Za-z0-9_])(?:\.net|asp\.net(?:\s+core)?|dotnet)(?![A-Za-z0-9_])", re.I),
    ("Ruby on Rails", _b(r"ruby\s+on\s+rails|rails"), re.I),
    ("Laravel", _b(r"laravel"), re.I),
    ("Flutter", _b(r"flutter"), re.I),
    ("iOS", r"(?<![A-Za-z0-9_])iOS(?![A-Za-z0-9_])", 0),
    ("Android", _b(r"android"), re.I),
    ("REST API", _b(r"rest(?:ful)?\s+apis?"), re.I),
    ("gRPC", _b(r"grpc"), re.I),
    ("WebSockets", _b(r"websockets?"), re.I),
    ("Microservices", _b(r"microservices?"), re.I),
    ("Distributed Systems", _b(r"distributed\s+systems?"), re.I),
    ("System Design", _b(r"system\s+design"), re.I),
    # AI / ML / Data Science
    ("LLM", _b(r"llms?|large\s+language\s+models?"), re.I),
    ("RAG", _b(r"rag|retrieval[\s-]+augmented\s+generation"), re.I),
    ("Generative AI", _b(r"generative\s+ai|genai|gen\s+ai"), re.I),
    ("Machine Learning", _b(r"machine\s+learning"), re.I),
    ("Deep Learning", _b(r"deep\s+learning"), re.I),
    ("NLP", _b(r"nlp|natural\s+language\s+processing"), re.I),
    ("Computer Vision", _b(r"computer\s+vision"), re.I),
    ("Prompt Engineering", _b(r"prompt\s+engineering"), re.I),
    ("Fine-Tuning", _b(r"fine[\s-]?tun(?:ing|e)"), re.I),
    ("PyTorch", _b(r"pytorch"), re.I),
    ("TensorFlow", _b(r"tensorflow"), re.I),
    ("Keras", _b(r"keras"), re.I),
    ("Scikit-learn", _b(r"scikit[\s-]?learn|sklearn"), re.I),
    ("Pandas", _b(r"pandas"), re.I),
    ("NumPy", _b(r"numpy"), re.I),
    ("SciPy", _b(r"scipy"), re.I),
    ("XGBoost", _b(r"xgboost"), re.I),
    ("LightGBM", _b(r"lightgbm"), re.I),
    ("Hugging Face", _b(r"hugging\s*face"), re.I),
    ("LangChain", _b(r"langchain|lang\s+chain"), re.I),
    ("LlamaIndex", _b(r"llamaindex|llama[\s-]?index"), re.I),
    ("LangGraph", _b(r"langgraph"), re.I),
    ("OpenAI API", _b(r"openai\s+api"), re.I),
    ("Vector Database", _b(r"vector\s+(?:databases?|dbs?|stores?)"), re.I),
    ("FAISS", _b(r"faiss"), re.I),
    ("Pinecone", _b(r"pinecone"), re.I),
    ("Qdrant", _b(r"qdrant"), re.I),
    ("ChromaDB", _b(r"chromadb|chroma\s+db"), re.I),
    ("Weaviate", _b(r"weaviate"), re.I),
    ("Milvus", _b(r"milvus"), re.I),
    ("pgvector", _b(r"pgvector"), re.I),
    ("MLOps", _b(r"mlops|ml\s+ops"), re.I),
    ("MLflow", _b(r"mlflow"), re.I),
    ("Kubeflow", _b(r"kubeflow"), re.I),
    ("Apache Airflow", _b(r"(?:apache\s+)?airflow"), re.I),
    ("dbt", _b(r"dbt"), re.I),
    ("Apache Spark", _b(r"(?:apache\s+)?spark|pyspark"), re.I),
    ("Apache Kafka", _b(r"(?:apache\s+)?kafka"), re.I),
    ("Apache Flink", _b(r"(?:apache\s+)?flink"), re.I),
    ("Hadoop", _b(r"hadoop"), re.I),
    ("Snowflake", _b(r"snowflake"), re.I),
    ("BigQuery", _b(r"bigquery|big\s+query"), re.I),
    ("Amazon Redshift", _b(r"(?:amazon\s+|aws\s+)?redshift"), re.I),
    ("Databricks", _b(r"databricks"), re.I),
    ("ETL", _b(r"etl|elt|extract\s+transform\s+load"), re.I),
    ("Data Warehousing", _b(r"data\s+warehous(?:e|es|ing)"), re.I),
    ("Time Series", _b(r"time[\s-]?series"), re.I),
    ("A/B Testing", _b(r"a/b\s+testing|ab\s+testing|split\s+testing"), re.I),
    ("Statistics", _b(r"statistics|statistical\s+(?:analysis|modeling)"), re.I),
    ("Tableau", _b(r"tableau"), re.I),
    ("Power BI", _b(r"power\s*bi"), re.I),
    ("Looker", _b(r"looker"), re.I),
    ("Excel", _b(r"(?:microsoft\s+|ms\s+)?excel"), re.I),
    ("Matplotlib", _b(r"matplotlib"), re.I),
    ("Plotly", _b(r"plotly"), re.I),
    ("Streamlit", _b(r"streamlit"), re.I),
    ("AI", r"(?<![A-Za-z0-9_])AI(?![A-Za-z0-9_])", 0),
    ("ML", r"(?<![A-Za-z0-9_])ML(?![A-Za-z0-9_])", 0),
    # Databases
    ("PostgreSQL", _b(r"postgresql|postgres"), re.I),
    ("MySQL", _b(r"mysql"), re.I),
    ("MariaDB", _b(r"mariadb"), re.I),
    ("SQLite", _b(r"sqlite"), re.I),
    ("SQL Server", _b(r"(?:microsoft\s+|ms\s+)?sql\s+server|mssql"), re.I),
    ("Oracle DB", _b(r"oracle\s+(?:db|database|sql)"), re.I),
    ("MongoDB", _b(r"mongodb|mongo\s*db"), re.I),
    ("Redis", _b(r"redis"), re.I),
    ("Elasticsearch", _b(r"elasticsearch|elastic\s+search"), re.I),
    ("OpenSearch", _b(r"opensearch"), re.I),
    ("DynamoDB", _b(r"dynamodb"), re.I),
    ("Cassandra", _b(r"cassandra"), re.I),
    ("Neo4j", _b(r"neo4j"), re.I),
    ("ClickHouse", _b(r"clickhouse"), re.I),
    ("DuckDB", _b(r"duckdb"), re.I),
    ("Supabase", _b(r"supabase"), re.I),
    ("Firebase", _b(r"firebase"), re.I),
    ("SQLAlchemy", _b(r"sqlalchemy"), re.I),
    ("Prisma", _b(r"prisma"), re.I),
    # Cloud / DevOps / Infrastructure
    ("AWS", _b(r"aws|amazon\s+web\s+services"), re.I),
    ("GCP", _b(r"gcp|google\s+cloud(?:\s+platform)?"), re.I),
    ("Azure", _b(r"(?:microsoft\s+)?azure"), re.I),
    ("Docker", _b(r"docker(?:\s+compose)?"), re.I),
    ("Kubernetes", _b(r"kubernetes|k8s"), re.I),
    ("Helm", _b(r"helm"), re.I),
    ("Terraform", _b(r"terraform"), re.I),
    ("Ansible", _b(r"ansible"), re.I),
    ("Pulumi", _b(r"pulumi"), re.I),
    ("CI/CD", _b(r"ci/cd|cicd|ci\s+cd|continuous\s+integration"), re.I),
    ("GitHub Actions", _b(r"github\s+actions"), re.I),
    ("GitLab CI", _b(r"gitlab\s+ci(?:/cd)?"), re.I),
    ("Jenkins", _b(r"jenkins"), re.I),
    ("CircleCI", _b(r"circleci"), re.I),
    ("ArgoCD", _b(r"argocd|argo\s+cd"), re.I),
    ("Linux", _b(r"linux"), re.I),
    ("Unix", _b(r"unix"), re.I),
    ("Nginx", _b(r"nginx"), re.I),
    ("Prometheus", _b(r"prometheus"), re.I),
    ("Grafana", _b(r"grafana"), re.I),
    ("Datadog", _b(r"datadog"), re.I),
    ("OpenTelemetry", _b(r"opentelemetry|otel"), re.I),
    ("Sentry", _b(r"sentry"), re.I),
    ("Git", _b(r"git(?!hub|lab)"), re.I),
    ("GitHub", _b(r"github"), re.I),
    ("GitLab", _b(r"gitlab"), re.I),
    ("Bitbucket", _b(r"bitbucket"), re.I),
    # Testing / Security / Product / Design / Enterprise
    ("Pytest", _b(r"pytest"), re.I),
    ("Jest", _b(r"jest"), re.I),
    ("Playwright", _b(r"playwright"), re.I),
    ("Cypress", _b(r"cypress"), re.I),
    ("Selenium", _b(r"selenium"), re.I),
    ("TDD", _b(r"tdd|test[\s-]driven\s+development"), re.I),
    ("Unit Testing", _b(r"unit\s+test(?:ing|s)?"), re.I),
    ("OAuth", _b(r"oauth\s*2?(?:\.0)?"), re.I),
    ("JWT", _b(r"jwt"), re.I),
    ("SOC 2", _b(r"soc\s*2"), re.I),
    ("GDPR", _b(r"gdpr"), re.I),
    ("HIPAA", _b(r"hipaa"), re.I),
    ("OWASP", _b(r"owasp"), re.I),
    ("Agile", _b(r"agile"), re.I),
    ("Scrum", _b(r"scrum"), re.I),
    ("Jira", _b(r"jira"), re.I),
    ("Figma", _b(r"figma"), re.I),
    ("Salesforce", _b(r"salesforce"), re.I),
    ("HubSpot", _b(r"hubspot"), re.I),
    ("SAP", _b(r"sap"), re.I),
    ("SEO", _b(r"seo"), re.I),
    ("Google Analytics", _b(r"google\s+analytics|ga4"), re.I),
    ("Financial Modeling", _b(r"financial\s+model(?:ing|ling)"), re.I),
    ("Product Management", _b(r"product\s+management"), re.I),
)

_COMPILED_SKILLS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pat, flags)) for name, pat, flags in _SKILL_SPECS
)

_SOFT_SKILL_SPECS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Communication", re.compile(_b(r"communication\s+skills?|strong\s+communicat(?:or|ion)|written\s+and\s+verbal\s+communication"), re.I)),
    ("Leadership", re.compile(_b(r"leadership|technical\s+leadership"), re.I)),
    ("Problem Solving", re.compile(_b(r"problem[\s-]solving|analytical\s+problem[\s-]solving"), re.I)),
    ("Collaboration", re.compile(_b(r"cross[\s-]functional\s+collaboration|collaborat(?:ion|ive)|teamwork|team\s+player"), re.I)),
    ("Mentoring", re.compile(_b(r"mentor(?:ing|ship)|coaching"), re.I)),
    ("Ownership", re.compile(_b(r"ownership|self[\s-]starter|autonomous"), re.I)),
    ("Stakeholder Management", re.compile(_b(r"stakeholder\s+management"), re.I)),
    ("Project Management", re.compile(_b(r"project\s+management"), re.I)),
    ("Analytical Thinking", re.compile(_b(r"analytical\s+(?:thinking|skills?)"), re.I)),
    ("Attention to Detail", re.compile(_b(r"attention\s+to\s+detail"), re.I)),
)

_CERT_SPECS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS Certified", re.compile(r"\baws\s+certified(?:\s+[a-z0-9\- ]{2,35})?\b", re.I)),
    ("GCP Professional", re.compile(r"\b(?:gcp|google\s+cloud)\s+(?:professional|associate)\s+certified\b|\bgoogle\s+cloud\s+certification\b", re.I)),
    ("Azure Certified", re.compile(r"\b(?:microsoft\s+)?azure\s+(?:certified|solutions\s+architect|administrator\s+associate)\b", re.I)),
    ("CKA", re.compile(r"\b(?:cka|certified\s+kubernetes\s+administrator)\b", re.I)),
    ("CKAD", re.compile(r"\b(?:ckad|certified\s+kubernetes\s+application\s+developer)\b", re.I)),
    ("PMP", re.compile(r"\b(?:pmp|project\s+management\s+professional)\b", re.I)),
    ("CISSP", re.compile(r"\bcissp\b", re.I)),
    ("CISM", re.compile(r"\bcism\b", re.I)),
    ("CompTIA Security+", re.compile(r"\bcomptia\s+security\+\b", re.I)),
    ("CPA", re.compile(r"\bcpa\b")),
    ("CFA", re.compile(r"\bcfa\b")),
    ("Scrum Master", re.compile(r"\b(?:certified\s+scrum\s+master|csm)\b", re.I)),
    ("ITIL", re.compile(r"\bitil\b", re.I)),
    ("Six Sigma", re.compile(r"\bsix\s+sigma\b", re.I)),
)

# --------------------------------------------------------------------------- Years / Education / Knockouts
_YEARS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:at\s+least|minimum(?:\s+of)?|min\.?|requires?\s+)?(\d{1,2})\s*(?:\+|plus)?"
        r"(?:\s*(?:-|–|to)\s*\d{1,2})?\s*(?:years?|yrs?)\s+(?:of\s+)?"
        r"(?:[a-z0-9+#/.-]+\s+){0,4}(?:experience|working\s+with|building|developing|in\s+(?:software|data|engineering|ml|ai|product|backend|frontend|cloud|devops|security|analytics|finance|sales|marketing))\b",
        re.I,
    ),
    re.compile(
        r"\bexperience\s*[:\-]\s*(?:at\s+least\s+|minimum\s+)?(\d{1,2})\s*(?:\+|plus)?\s*(?:years?|yrs?)\b",
        re.I,
    ),
)
_COMPANY_AGE_RE = re.compile(
    r"\b(?:for\s+(?:over|more\s+than)\s+\d+\s+years|years\s+in\s+business|years\s+of\s+(?:industry\s+leadership|history|excellence|innovation|serving))\b",
    re.I,
)

_DEGREE_LINE_RE = re.compile(
    r"\b(?:bachelor(?:'s|s)?|b\.?s\.?c?\.?|b\.?a\.?|b\.?eng\.?|b\.?tech\.?|"
    r"master(?:'s|s)?|m\.?s\.?c?\.?|m\.?eng\.?|mba|ph\.?d\.?|doctorate|doctoral|"
    r"undergraduate\s+degree|university\s+degree|degree\s+in)\b",
    re.I,
)
_GRAD_PROJECT_RE = re.compile(
    r"\b(?:graduation\s+project|capstone\s+project|bachelor(?:'s)?\s+thesis|master(?:'s)?\s+thesis)\b",
    re.I,
)

_WORK_AUTH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:no|not|unable\s+to|cannot|can\s?not|will\s+not|won't|do\s+not|does\s+not)\s+"
        r"(?:offer(?:ing)?|provide|providing|support(?:ing)?|sponsor(?:ing)?\s+)?"
        r"(?:any\s+)?(?:current\s+or\s+future\s+)?(?:visa|work\s+permit|employer)?\s*sponsorship\b[^.\n;]{0,60}",
        re.I,
    ),
    re.compile(
        r"\bwithout\s+(?:the\s+need\s+for\s+|requiring\s+|needing\s+)?(?:current\s+or\s+future\s+)?(?:visa|employer)?\s*sponsorship\b[^.\n;]{0,40}",
        re.I,
    ),
    re.compile(
        r"\b(?:must|required\s+to|need\s+to|legally)\s+(?:be\s+)?(?:authori[sz]ed|eligible|permitted)\s+to\s+work\s+in\s+[^.\n;]{2,60}",
        re.I,
    ),
    re.compile(
        r"\b(?:valid\s+)?(?:work\s+permit|work\s+authorization|right\s+to\s+work)\s+(?:in\s+[^.\n;]{2,40})?(?:is\s+)?(?:required|mandatory)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:u\.?s\.?|us|eu|uk|canadian|australian)\s+citizenship\s+(?:is\s+)?(?:required|mandatory|only)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:active\s+)?(?:ts/sci|top\s+secret|secret|security)\s+clearance\s+(?:is\s+)?(?:required|mandatory|needed|preferred)?\b[^.\n;]{0,40}",
        re.I,
    ),
)

_SPOKEN_LANGUAGES = (
    "English", "German", "French", "Spanish", "Italian", "Dutch", "Portuguese",
    "Arabic", "Mandarin", "Chinese", "Japanese", "Korean", "Polish", "Swedish",
    "Norwegian", "Danish", "Finnish", "Turkish", "Russian", "Hindi",
)
_SPOKEN_LANG_ALT = "|".join(_SPOKEN_LANGUAGES)
_REQ_LANG_RE = re.compile(
    rf"\b(?:(?:fluent|native|bilingual|proficient|business\s+fluent|c1|c2|b2)\s+(?:in\s+)?(?P<l1>{_SPOKEN_LANG_ALT})"
    rf"|(?P<l2>{_SPOKEN_LANG_ALT})\s*(?:\((?:fluent|native|c1|c2|b2|required|mandatory)\)|(?:is|are)\s+(?:required|mandatory|essential)))",
    re.I,
)
_NEG_LANG_RE = re.compile(
    rf"\b(?:no|not|without)\s+(?:prior\s+)?(?:{_SPOKEN_LANG_ALT})\s+(?:skills?\s+)?(?:required|needed)",
    re.I,
)

# Fallback noun-phrase extraction when no curated skill matched (non-tech roles)
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "have", "will", "are", "you", "your",
    "our", "their", "about", "into", "over", "under", "through", "such", "must", "should",
    "would", "could", "years", "year", "experience", "working", "work", "role", "team",
    "strong", "ability", "skills", "skill", "knowledge", "understanding", "proven", "required",
    "preferred", "plus", "bonus", "nice", "good", "excellent", "great", "high", "using", "used",
    "including", "across", "within", "between", "both", "other", "more", "most", "some", "all",
    "any", "can", "may", "not", "but", "who", "what", "where", "when", "how", "why", "etc",
    "degree", "bachelor", "master", "equivalent", "related", "field", "minimum", "least",
})


def _dedupe_preserve(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        s = item.strip()
        if not s:
            continue
        key = s.lower()
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def _strip_markup(text: str) -> str:
    if "<" in text and ">" in text:
        text = _BLOCK_TAG_RE.sub("\n", text)
        text = _ANY_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    out: list[str] = []
    prev_blank = False
    for ln in lines:
        if not ln:
            if out and not prev_blank:
                out.append("")
            prev_blank = True
        else:
            out.append(ln)
            prev_blank = False
    return "\n".join(out).strip()


def _is_rejected_title_line(text: str) -> bool:
    s = re.sub(r"\s+", " ", text or "").strip()
    if not s:
        return True
    if _NON_TITLE_HEADER_RE.match(s) or _classify_heading(s) is not None:
        return True
    if _REQ_SENTENCE_RE.match(s):
        return True
    if s.endswith(".") and len(s.split()) > 6:
        return True
    return False


def _extract_prose_role(lines: list[str]) -> str:
    for ln in lines:
        m = _PROSE_ROLE_RE.search(ln)
        if not m:
            continue
        raw_role = re.sub(r"\s+", " ", m.group("role")).strip(" -–—:!,.")
        if raw_role and len(raw_role) <= 80 and not _is_rejected_title_line(raw_role):
            return raw_role
    return ""


def _infer_header_metadata(
    lines: list[str],
    *,
    title: str = "",
    company: str = "",
) -> tuple[str, str, str]:
    inferred_title = title.strip()
    inferred_company = company.strip()
    inferred_location = ""

    top_lines = [ln for ln in lines[:14] if ln]
    for ln in top_lines:
        if not inferred_title:
            m = _TITLE_LABEL_RE.match(ln)
            if m:
                cand = m.group(1).strip()
                if cand and not _is_rejected_title_line(cand):
                    inferred_title = cand
                continue
        if not inferred_company:
            m = _COMPANY_LABEL_RE.match(ln)
            if m:
                inferred_company = m.group(1).strip()
                continue
        if not inferred_location:
            m = _LOCATION_LABEL_RE.match(ln)
            if m:
                inferred_location = m.group(1).strip()
                continue

    for ln in top_lines[:5]:
        if _BULLET_PREFIX_RE.match(ln):
            continue
        clean_ln = ln.lstrip("# ").strip()
        if not clean_ln:
            continue
        if not inferred_title:
            prose_title = _extract_prose_role([clean_ln])
            if prose_title:
                inferred_title = prose_title
                continue
        if len(clean_ln) > 110 or _is_rejected_title_line(clean_ln):
            continue
        if _TITLE_LABEL_RE.match(clean_ln) or _COMPANY_LABEL_RE.match(clean_ln) or _LOCATION_LABEL_RE.match(clean_ln):
            continue

        m_at = _HEADER_AT_RE.match(clean_ln)
        if m_at:
            if not inferred_title:
                inferred_title = m_at.group("title").strip()
            if not inferred_company:
                inferred_company = m_at.group("company").strip()
            continue

        m_sep = _HEADER_SEP_RE.match(clean_ln)
        if m_sep:
            left = m_sep.group("left").strip()
            right = m_sep.group("right").strip()
            left_is_role = bool(_ROLE_HINT_RE.search(left))
            right_is_role = bool(_ROLE_HINT_RE.search(right))
            if left_is_role and not right_is_role:
                if not inferred_title:
                    inferred_title = left
                if not inferred_company and not _LOCATION_MODE_RE.fullmatch(right):
                    inferred_company = right
                elif not inferred_location and _LOCATION_MODE_RE.search(right):
                    inferred_location = right
            elif right_is_role and not left_is_role:
                if not inferred_company:
                    inferred_company = left
                if not inferred_title:
                    inferred_title = right
            elif not inferred_title:
                inferred_title = left
            continue

        if not inferred_title and (len(clean_ln.split()) <= 10 or _ROLE_HINT_RE.search(clean_ln)):
            inferred_title = clean_ln
            continue
        if inferred_title and not inferred_company and len(clean_ln.split()) <= 6 and not _ROLE_HINT_RE.search(clean_ln):
            if _LOCATION_MODE_RE.search(clean_ln):
                if not inferred_location:
                    inferred_location = clean_ln
            elif not clean_ln.endswith("."):
                inferred_company = clean_ln

    if not inferred_title:
        inferred_title = _extract_prose_role([ln for ln in lines[:20] if ln])

    if not inferred_company:
        head_blob = " ".join(top_lines[:8])
        m_co = _INLINE_COMPANY_RE.search(head_blob)
        if m_co:
            inferred_company = m_co.group(1).strip()

    if not inferred_location:
        head_blob = "\n".join(top_lines[:10])
        m_loc = _LOCATION_MODE_RE.search(head_blob)
        if m_loc:
            inferred_location = m_loc.group(1).strip(" ()-–—")

    return inferred_title, inferred_company, inferred_location


def _classify_heading(line: str) -> str | None:
    s = line.strip()
    if not s or len(s) > 85 or _BULLET_PREFIX_RE.match(s):
        return None
    if _NICE_HEADER_RE.match(s):
        return "nice_to_have"
    if _MUST_HEADER_RE.match(s):
        return "must_have"
    if _RESP_HEADER_RE.match(s):
        return "responsibilities"
    if _OTHER_HEADER_RE.match(s):
        return "other"
    return None


def _split_sections(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {
        "header": [],
        "must_have": [],
        "nice_to_have": [],
        "responsibilities": [],
        "other": [],
    }
    current = "header"
    for ln in lines:
        if not ln:
            continue
        heading = _classify_heading(ln)
        if heading is not None:
            current = heading
            continue
        sections[current].append(ln)
    return sections


def _extract_skills_from_text(text: str) -> list[str]:
    found: list[str] = []
    for name, rx in _COMPILED_SKILLS:
        if rx.search(text):
            found.append(name)
    return found


def _extract_fallback_terms(lines: list[str], limit: int = 12) -> list[str]:
    """Extract concise domain phrases when a valid JD has no curated tech skills."""
    candidates: list[str] = []
    for ln in lines:
        cleaned = _BULLET_PREFIX_RE.sub("", ln).strip()
        if not cleaned or len(cleaned) < 4:
            continue
        # Split on commas / semicolons / slashes to find short skill-like chunks
        for chunk in re.split(r"[,;/]|\band\b", cleaned):
            chunk_s = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9+#]+$", "", chunk).strip()
            words = [w for w in re.findall(r"[A-Za-z0-9+#.-]+", chunk_s) if len(w) >= 2]
            if not words or len(words) > 4:
                continue
            sig = [w for w in words if w.lower() not in _STOPWORDS]
            if sig:
                phrase = " ".join(words)
                if len(phrase) >= 3:
                    candidates.append(phrase)
                    if len(candidates) >= limit * 2:
                        break
        if len(candidates) >= limit * 2:
            break
    return _dedupe_preserve(candidates)[:limit]


def _extract_min_years(preferred_text: str, full_text: str) -> int | None:
    for blob in (preferred_text, full_text):
        if not blob:
            continue
        years: list[int] = []
        for rx in _YEARS_PATTERNS:
            for m in rx.finditer(blob):
                ctx_start = max(0, m.start() - 40)
                ctx_end = min(len(blob), m.end() + 40)
                ctx = blob[ctx_start:ctx_end]
                if _COMPANY_AGE_RE.search(ctx):
                    continue
                val = int(m.group(1))
                if 0 < val <= 25:
                    years.append(val)
        if years:
            return min(years)
    return None


def _extract_education(lines: list[str]) -> tuple[str, bool]:
    grad_req = False
    edu_clauses: list[str] = []
    for ln in lines:
        if _GRAD_PROJECT_RE.search(ln):
            grad_req = True
        if _DEGREE_LINE_RE.search(ln):
            cleaned = _BULLET_PREFIX_RE.sub("", ln).strip()
            # Trim very long paragraphs to the matching sentence
            if len(cleaned) > 180:
                for sent in re.split(r"(?<=[.!?;])\s+", cleaned):
                    if _DEGREE_LINE_RE.search(sent):
                        cleaned = sent.strip()
                        break
            edu_clauses.append(cleaned[:180])
    deduped = _dedupe_preserve(edu_clauses)
    return ("; ".join(deduped[:2]), grad_req)


def _extract_work_authorization(text: str) -> str:
    matches: list[str] = []
    for rx in _WORK_AUTH_PATTERNS:
        for m in rx.finditer(text):
            snippet = re.sub(r"\s+", " ", m.group(0)).strip(" .;,:-–—")
            if snippet:
                matches.append(snippet)
    deduped = _dedupe_preserve(matches)
    return "; ".join(deduped[:2])


def _extract_required_languages(lines: list[str]) -> list[str]:
    langs: list[str] = []
    for ln in lines:
        if _NEG_LANG_RE.search(ln) or _LINE_NICE_HINT_RE.search(ln):
            continue
        for m in _REQ_LANG_RE.finditer(ln):
            lang = (m.group("l1") or m.group("l2") or "").strip()
            if lang:
                langs.append(lang.capitalize())
    return _dedupe_preserve(langs)


def _extract_certifications(lines: list[str]) -> list[str]:
    certs: list[str] = []
    for ln in lines:
        if _LINE_NICE_HINT_RE.search(ln):
            continue
        for name, rx in _CERT_SPECS:
            if rx.search(ln):
                certs.append(name)
    return _dedupe_preserve(certs)


def _extract_apply_email(text: str) -> str:
    for m in _EMAIL_RE.finditer(text):
        addr = m.group(0)
        if not addr.lower().startswith(("noreply@", "no-reply@", "donotreply@")):
            return addr
    return ""


def fallback_extract_jd(jd_text: str, *, title: str = "", company: str = "") -> JDData:
    """Deterministically extract a ``JDData`` object from raw job description text.

    Performs zero LLM calls. Sanitizes untrusted text via
    ``jh_core.posting_guard.sanitize_posting_text`` before parsing.
    """
    sanitized = sanitize_posting_text(jd_text or "").text
    cleaned = _strip_markup(sanitized)
    if not cleaned:
        return JDData(title=title.strip(), company=company.strip())

    lines = [ln for ln in cleaned.split("\n") if ln.strip()]
    inferred_title, inferred_company, inferred_location = _infer_header_metadata(
        lines, title=title, company=company
    )
    sections = _split_sections(lines)

    must_skills: list[str] = []
    nice_skills: list[str] = []
    responsibilities: list[str] = []

    # 1. Explicit must_have section (respecting per-line nice-to-have qualifiers)
    for ln in sections["must_have"]:
        sk = _extract_skills_from_text(ln)
        if _LINE_NICE_HINT_RE.search(ln) and not _LINE_MUST_HINT_RE.search(ln):
            nice_skills.extend(sk)
        else:
            must_skills.extend(sk)

    # 2. Explicit nice_to_have section
    for ln in sections["nice_to_have"]:
        nice_skills.extend(_extract_skills_from_text(ln))

    # 3. Responsibilities section
    for ln in sections["responsibilities"]:
        clean_resp = _BULLET_PREFIX_RE.sub("", ln).strip()
        if len(clean_resp) >= 12:
            responsibilities.append(clean_resp)
        # Skills named in responsibilities also signal core tech when no requirements section exists
        if not sections["must_have"]:
            if _LINE_NICE_HINT_RE.search(ln):
                nice_skills.extend(_extract_skills_from_text(ln))
            else:
                must_skills.extend(_extract_skills_from_text(ln))

    # 4. Header / unstructured lines (when JD lacks explicit requirement headings or mentions skills up top)
    for ln in sections["header"]:
        sk = _extract_skills_from_text(ln)
        if not sk:
            continue
        if _LINE_NICE_HINT_RE.search(ln) and not _LINE_MUST_HINT_RE.search(ln):
            nice_skills.extend(sk)
        else:
            must_skills.extend(sk)

    # If still empty, scan responsibilities + remaining text for skills
    if not must_skills and not nice_skills:
        for ln in sections["responsibilities"] + sections["other"]:
            sk = _extract_skills_from_text(ln)
            if _LINE_NICE_HINT_RE.search(ln):
                nice_skills.extend(sk)
            else:
                must_skills.extend(sk)

    # Final fallback for non-tech roles with no curated skill matches
    if not must_skills and not nice_skills:
        req_pool = sections["must_have"] or sections["responsibilities"] or lines[1:]
        must_skills = _extract_fallback_terms(req_pool, limit=10)

    must_deduped = _dedupe_preserve(must_skills)
    must_keys = {k.lower() for k in must_deduped}
    nice_deduped = [k for k in _dedupe_preserve(nice_skills) if k.lower() not in must_keys]

    # Soft skills across requirement + responsibility sections
    soft_pool = "\n".join(sections["must_have"] + sections["nice_to_have"] + sections["responsibilities"] or lines)
    soft_skills = _dedupe_preserve(
        name for name, rx in _SOFT_SKILL_SPECS if rx.search(soft_pool)
    )

    req_lines = sections["must_have"] + sections["header"]
    req_text = "\n".join(req_lines)
    min_years = _extract_min_years(req_text, cleaned)
    education_requirements, grad_project_requirement = _extract_education(
        sections["must_have"] + sections["header"] + sections["nice_to_have"]
    )
    certifications = _extract_certifications(sections["must_have"] + sections["header"])
    languages = _extract_required_languages(sections["must_have"] + sections["header"])
    work_authorization = _extract_work_authorization(cleaned)
    apply_email = _extract_apply_email(cleaned)

    return JDData(
        title=inferred_title,
        company=inferred_company,
        location=inferred_location,
        must_have=must_deduped,
        nice_to_have=nice_deduped,
        education_requirements=education_requirements,
        grad_project_requirement=grad_project_requirement,
        certifications=certifications,
        responsibilities=_dedupe_preserve(responsibilities)[:12],
        soft_skills=soft_skills,
        languages=languages,
        apply_email=apply_email,
        work_authorization=work_authorization,
        min_years=min_years,
    )

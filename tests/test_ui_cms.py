from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from app.pagination import iter_page, normalize_page, page_url
from app.services.cms import get_cms, save_group
from app.services.seo import llms_txt

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "app" / "templates"


def test_pagination_normalizes_page_and_per_page():
    # The product uses one fixed page size: ten rows on every table.
    assert normalize_page(99, 25, 42) == (5, 10, 40, 5)
    assert normalize_page("bad", 7, 10) == (1, 10, 0, 1)
    assert normalize_page(5, 10, 0) == (1, 10, 0, 1)


def test_page_url_preserves_filters_and_drops_paging_keys():
    assert page_url("/admin/audit", {"q": "login", "action": "", "page": 4, "per_page": 50}) == "/admin/audit?q=login"
    assert page_url("/leads", {"tier": "hot", "status": "new"}) == "/leads?tier=hot&status=new"


def test_iter_page_returns_template_ready_shape():
    result = iter_page(range(23), page=3, per_page=10)
    assert result["rows"] == [20, 21, 22]
    assert result["page"] == 3
    assert result["total_pages"] == 3
    assert result["range_text"] == "Showing 21-23 of 23"


def test_legal_cms_defaults_are_editable(db):
    content = get_cms(db)
    assert content["legal"]["privacy_title"] == "Privacy Policy"
    assert "## Who we are" in content["legal"]["privacy_body"]
    assert content["legal"]["terms_title"] == "Terms of Service"

    save_group(db, "legal", {"privacy_title": "Our Privacy Promise"})
    db.commit()
    updated = get_cms(db)
    assert updated["legal"]["privacy_title"] == "Our Privacy Promise"
    assert "## What we process" in updated["legal"]["privacy_body"]


def test_llms_txt_includes_legal_pages(db):
    content = get_cms(db)
    text = llms_txt(content, [])
    assert "/privacy" in text
    assert "/terms" in text


def test_favicon_and_base_links_exist():
    static = ROOT / "app" / "static"
    assert (static / "favicon.svg").is_file()
    assert (static / "favicon.ico").is_file()
    assert (static / "apple-touch-icon.png").is_file()
    base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert 'rel="icon"' in base
    assert "favicon.svg" in base
    assert 'rel="apple-touch-icon"' in base
    assert "js/htmx.min.js" in base
    assert "unpkg.com" not in base
    assert (static / "js" / "htmx.min.js").is_file()
    assert (static / "js" / "LICENSE-htmx.txt").is_file()


def test_shared_pagination_macro_renders_range_and_per_page():
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    template = env.from_string(
        '{% from "components/macros.html" import pagination %}'
        '{{ pagination(page, total_pages, base_url="/admin/audit", range_text=range_text, '
        'per_page=per_page, params={"action": "login"}) }}'
    )
    html = template.render(page=2, total_pages=4, range_text="Showing 11-20 of 40", per_page=10)
    assert "Showing 11-20 of 40" in html
    assert 'class="lf-table-footer"' in html
    assert 'name="per_page"' in html
    assert 'value="login"' in html
    assert 'aria-current="page"' in html
    assert html.count("<option") == 1
    assert 'value="25"' not in html and 'value="50"' not in html


def test_blog_editor_includes_preview_and_seo_controls():
    source = (TEMPLATES / "admin" / "blog_edit.html").read_text(encoding="utf-8")
    assert 'id="lf-preview-toggle"' in source
    assert 'id="lf-seo-score"' in source
    assert 'name="meta_title"' in source
    assert 'name="meta_description"' in source
    assert "Markdown" in source


def test_admin_workspaces_are_visually_distinct():
    layout = (TEMPLATES / "layouts" / "admin.html").read_text(encoding="utf-8")
    assert "lf-nav-label" in layout
    assert "Data Connections" in layout
    assert "AI Engine" in layout
    assert "Gateway Setup" in layout

    workspace_classes = {
        "admin/providers.html": "lf-workspace-sources",
        "admin/ai_providers.html": "lf-workspace-ai",
        "admin/payment_providers.html": "lf-workspace-gateway",
        "admin/payments.html": "lf-workspace-revenue",
    }
    for name, css_class in workspace_classes.items():
        assert css_class in (TEMPLATES / name).read_text(encoding="utf-8")


def test_blog_editor_keeps_actions_at_the_top():
    source = (TEMPLATES / "admin" / "blog_edit.html").read_text(encoding="utf-8")
    assert "lf-editor-topbar" in source
    assert 'name="publish_action"' in source
    assert 'value="publish"' in source
    assert source.index("lf-editor-topbar") < source.index("lf-editor-grid")


def test_blog_editor_focuses_the_title_and_sidebar_scrolls_independently():
    editor = (TEMPLATES / "admin" / "blog_edit.html").read_text(encoding="utf-8")
    assert 'id="blog-title"' in editor and "autofocus" in editor
    layout = (TEMPLATES / "layouts" / "admin.html").read_text(encoding="utf-8")
    assert "window.scrollTo" not in layout
    css = (ROOT / "app" / "static" / "css" / "theme.css").read_text(encoding="utf-8")
    assert ".lf-app-sidebar" in css and "overflow-y: auto" in css


def test_four_admin_workflow_templates_are_behaviourally_distinct():
    sources = (TEMPLATES / "admin" / "providers.html").read_text(encoding="utf-8")
    assert "requires_api_key" in sources
    assert "No API key required" in sources
    assert 'name="key_secret"' not in sources

    ai = (TEMPLATES / "admin" / "ai_providers.html").read_text(encoding="utf-8")
    assert "One provider is edited here" in ai
    assert "Add provider" not in ai and "+ Add" not in ai
    assert "delete" not in ai.lower()

    gateways = (TEMPLATES / "admin" / "payment_providers.html").read_text(encoding="utf-8")
    assert "RAZORPAY SETUP" in gateways and "STRIPE SETUP" in gateways
    assert "/billing/webhook/stripe" in gateways
    assert "Add another payment provider" not in gateways

    payments = (TEMPLATES / "admin" / "payments.html").read_text(encoding="utf-8")
    assert "Gateway" in payments and "Status" in payments
    assert "10 per page" in payments

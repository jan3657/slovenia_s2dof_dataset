

# ── the cap must bound MATCHES, not candidates, and must not be silent ────────
def test_cap_bounds_matching_collections_not_link_order(monkeypatch):
    """The cap previously sliced child links in catalog order BEFORE the bbox
    test, so with 823 children and a cap of 40 it silently kept the first 40
    in link order and bbox-filtered those. Coverage became an accident of link
    ordering. The cap must bound how many MATCHING collections are taken."""
    from data.aerial.drivers.discovery.stac_static import StacStaticDiscovery

    # 20 non-matching collections first, then 3 that do intersect the AOI.
    far = {"type": "Collection", "gsd": 0.3,
           "extent": {"spatial": {"bbox": [[100.0, -80.0, 101.0, -79.0]]}}}
    near = {"type": "Collection", "gsd": 0.3,
            "extent": {"spatial": {"bbox": [[174.0, -41.5, 175.0, -40.5]]}}}
    catalog = {"type": "Catalog", "links": [
        {"rel": "child", "href": f"./c{i}/collection.json"} for i in range(23)]}
    docs = {f"https://x/c{i}/collection.json": (far if i < 20 else near)
            for i in range(23)}

    d = StacStaticDiscovery(endpoint="https://x/catalog.json", max_collections=3)
    monkeypatch.setattr(d, "_get_json",
                        lambda url: catalog if url == "https://x/catalog.json"
                        else docs[url])
    got = d.selected_collections((174.2, -41.4, 174.9, -40.6))
    assert len(got) == 3, "cap must yield 3 MATCHING collections, not 0"


def test_walk_reports_what_the_cap_dropped(monkeypatch):
    """A bounded walk that does not say what it dropped reads as complete
    coverage when it is not."""
    from data.aerial.drivers.discovery.stac_static import StacStaticDiscovery

    near = {"type": "Collection", "gsd": 0.3,
            "extent": {"spatial": {"bbox": [[174.0, -41.5, 175.0, -40.5]]}}}
    catalog = {"type": "Catalog", "links": [
        {"rel": "child", "href": f"./c{i}/collection.json"} for i in range(10)]}
    docs = {f"https://x/c{i}/collection.json": near for i in range(10)}

    d = StacStaticDiscovery(endpoint="https://x/catalog.json", max_collections=4)
    monkeypatch.setattr(d, "_get_json",
                        lambda url: catalog if url == "https://x/catalog.json"
                        else docs[url])
    d.selected_collections((174.2, -41.4, 174.9, -40.6))
    stats = d.last_walk_stats
    assert stats["matched"] == 4
    assert stats["cap_reached"] is True
    assert stats["children_total"] == 10
    assert stats["examined"] == 4

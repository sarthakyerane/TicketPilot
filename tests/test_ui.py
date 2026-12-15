from streamlit.testing.v1 import AppTest


def test_ui_pages_query_and_safe_sql_without_providers():
    app = AppTest.from_file("streamlit_app.py").run(timeout=20)
    assert not app.exception
    for page in app.sidebar.radio[0].options:
        app.sidebar.radio[0].set_value(page).run(timeout=20)
        assert not app.exception
        if "NL Query" in page:
            app.text_area[0].set_value("How many tickets are currently open?")
            app.button[0].click().run(timeout=20)
            assert not app.error and not app.exception
            assert any("111" in element.value for element in app.text)
            assert any("offline" in element.value.lower() for element in app.warning)
        if "Anomalies" in page:
            app.button[0].click().run(timeout=20)
            assert not app.error and not app.exception
        if "SQL Explorer" in page:
            app.text_area[0].set_value("DELETE FROM tickets_tbl RETURNING ticket_id")
            app.button[0].click().run(timeout=20)
            assert app.error
            app.text_area[0].set_value("SELECT COUNT(*) AS n FROM tickets_tbl")
            app.button[0].click().run(timeout=20)
            assert not app.error and not app.exception

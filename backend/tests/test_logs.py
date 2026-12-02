"""The DAQ log tabs: text logs cut into entries, log4j XML read.

    python tests/test_logs.py
"""

from app import logs


def test_text():
    text = ("half a line\n"
            "(11:06:50 - 02/12/2026) INFO - rcc_gui - \nStarted run #428\nthe note\n"
            "(11:40:46 - 02/12/26) DEBUG - rcc - Storage[1] : stopped\n"
            "(11:40:33 - 02/12/2026) DEBUG - Mutant[master]: Setting 'run' bit!\n"
            "(11:40:41 - 02/12/2026) DEBUG - CoBo[0]:    - write packet FIFO is not full\n<DataLinkSet>\n")
    e = logs.parse_text(text, cut=True)
    assert [x["text"] for x in e] == ["Started run #428", "Storage[1] : stopped", "Mutant[master]: Setting 'run' bit!",
                                       "CoBo[0]:    - write packet FIFO is not full"], e
    assert e[0]["more"] == "the note" and e[0]["who"] == "rcc_gui" and e[1]["who"] == "rcc" and e[2]["who"] == ""
    assert e[3]["more"] == "<DataLinkSet>"
    assert e[0]["at"] == 1796209610                                                  # stamps are UTC
    assert [x["text"] for x in logs.parse_text("a\nb\n", cut=False)] == ["a", "b"]     # no stamps: a line each


def test_xml():
    text = '''<log4j:event logger="rcc_gui" timestamp="1796211498428" sequenceNumber="821" level="INFO" thread="AWT">
<log4j:message><![CDATA[Started run #432
only cobo0-asad0]]></log4j:message>
<log4j:throwable><![CDATA[java.lang.X
  at y]]></log4j:throwable>
<log4j:properties>
    <log4j:data name="hostname" value="CENS-ALPHA-00"/>
</log4j:properties>
</log4j:event>'''
    (e,) = logs.parse_xml(text)
    assert (e["who"], e["level"], e["text"], e["more"]) == ("rcc_gui", "INFO", "Started run #432", "only cobo0-asad0")
    assert e["thrown"].startswith("java.lang.X") and e["props"] == {"hostname": "CENS-ALPHA-00"} and e["at"] == 1796211498.428


def test_terminal():
    raw = "Script started on Wed\r\n\x1b[1;32maws>\x1b[0m load\r\nprogress 10%\rprogress 100%\r\n\x1b]0;title\x07done\r\n"
    assert logs.clean_terminal(raw).split("\n")[:4] == ["Script started on Wed", "aws> load", "progress 100%", "done"]
    assert [e["text"] for e in logs.parse_text(logs.clean_terminal(raw), cut=False)] == ["Script started on Wed", "aws> load", "progress 100%", "done"]


if __name__ == "__main__":
    test_terminal()
    test_text()
    test_xml()
    print("ok")

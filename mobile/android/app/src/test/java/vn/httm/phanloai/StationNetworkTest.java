package vn.httm.phanloai;

import static org.junit.Assert.*;

import org.junit.Test;

public class StationNetworkTest {

    @Test
    public void stationRequiresHttps() throws Exception {
        var xml = javax.xml.parsers.DocumentBuilderFactory.newInstance().newDocumentBuilder()
            .parse(new java.io.File("src/main/res/xml/network_security_config.xml"));
        var base = (org.w3c.dom.Element) xml.getElementsByTagName("base-config").item(0);
        assertEquals("false", base.getAttribute("cleartextTrafficPermitted"));
    }
}

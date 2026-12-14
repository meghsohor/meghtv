package dev.meghsohor.meghtv.data.remote

import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.X509TrustManager
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.fail
import org.junit.Test

class TlsTest {

  private val roots = bundledRoots().let { store -> store.aliases().toList().map { store.getCertificate(it) as X509Certificate } }
  private val chain = arrayOf(roots[0])

  @Test
  fun bundledRootsAreFourSelfSignedCertificates() {
    assertEquals(4, roots.size)
    roots.forEach {
      assertEquals(it.subjectX500Principal, it.issuerX500Principal)
      it.verify(it.publicKey)
    }
  }

  @Test
  fun bundledRootsAreNotAskedWhenTheSystemTrustsTheChain() {
    val bundled = FakeTrustManager(refusal = null)
    WithBundledRoots(FakeTrustManager(refusal = null), bundled).checkServerTrusted(chain, "RSA")
    assertEquals(0, bundled.checks)
  }

  @Test
  fun aChainTheSystemRefusesIsTrustedWhenABundledRootAcceptsIt() {
    val bundled = FakeTrustManager(refusal = null)
    WithBundledRoots(FakeTrustManager(CertificateException("system")), bundled).checkServerTrusted(chain, "RSA")
    assertEquals(1, bundled.checks)
  }

  @Test
  fun aChainBothRefuseFailsWithTheSystemsError() {
    val systemRefusal = CertificateException("system")
    try {
      WithBundledRoots(FakeTrustManager(systemRefusal), FakeTrustManager(CertificateException("bundled"))).checkServerTrusted(chain, "RSA")
      fail("the chain was trusted")
    } catch (e: CertificateException) {
      assertSame(systemRefusal, e)
    }
  }

  @Test
  fun acceptedIssuersAreBothSets() {
    val system = FakeTrustManager(refusal = null, issuers = arrayOf(roots[0]))
    val bundled = FakeTrustManager(refusal = null, issuers = arrayOf(roots[1], roots[2]))
    assertArrayEquals(arrayOf(roots[0], roots[1], roots[2]), WithBundledRoots(system, bundled).acceptedIssuers)
  }
}

private class FakeTrustManager(private val refusal: CertificateException?, private val issuers: Array<X509Certificate> = emptyArray()) : X509TrustManager {
  var checks = 0

  override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) = Unit

  override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
    checks++
    refusal?.let { throw it }
  }

  override fun getAcceptedIssuers() = issuers
}

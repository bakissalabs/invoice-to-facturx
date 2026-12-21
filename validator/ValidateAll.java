import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.stream.Stream;
import javax.xml.transform.stream.StreamSource;
import net.sf.saxon.s9api.Processor;
import net.sf.saxon.s9api.SaxonApiException;
import net.sf.saxon.s9api.XsltExecutable;
import org.mustangproject.ZUGFeRD.ZUGFeRDImporter;
import org.mustangproject.validator.ZUGFeRDValidator;

/**
 * Validates every PDF of a directory in one JVM: Mustang (XSD, EN 16931 Schematron, PDF/A-3),
 * then the French BR-FR Schematron (CTC-FR, compiled to XSLT 2 by the FNFE-MPE) run by the
 * Saxon-HE that Mustang bundles. Writes {@code <name>.xml} (Mustang) and {@code <name>.svrl}
 * (BR-FR) per file.
 *
 * <p>Usage: {@code ValidateAll <input dir> <report dir>}. Prints {@code <file> valid|invalid}
 * per file and exits with 3 if any file is invalid. Any other non-zero exit is a failure of the
 * validator itself, not a verdict.
 */
public final class ValidateAll {
  private static final int SOME_INVALID = 3;

  private static final String BR_FR = "/validator/BR-FR-Flux2-Schematron-CII.xslt";

  private ValidateAll() {}

  /** The SVRL of the BR-FR rules over the CII XML embedded in {@code file}. */
  private static String brFr(Processor saxon, XsltExecutable rules, Path file)
      throws SaxonApiException {
    byte[] xml = new ZUGFeRDImporter(file.toString()).getRawXML();
    if (xml == null) {
      return "<svrl:schematron-output xmlns:svrl=\"http://purl.oclc.org/dsdl/svrl\">"
          + "<svrl:failed-assert id=\"NO-XML\"><svrl:text>no embedded XML</svrl:text>"
          + "</svrl:failed-assert></svrl:schematron-output>";
    }
    StringWriter out = new StringWriter();
    StreamSource source = new StreamSource(new ByteArrayInputStream(xml));
    rules.load30().transform(source, saxon.newSerializer(out));
    return out.toString();
  }

  private static String escape(String text) {
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;");
  }

  public static void main(String[] args) throws IOException {
    if (args.length != 2) {
      System.err.println("usage: ValidateAll <input dir> <report dir>");
      System.exit(2);
    }
    Path input = Path.of(args[0]);
    Path reports = Path.of(args[1]);
    Files.createDirectories(reports);
    List<Path> files;
    try (Stream<Path> listing = Files.list(input)) {
      files = listing.filter(p -> p.toString().endsWith(".pdf")).sorted().toList();
    }
    Processor saxon = new Processor(false);
    XsltExecutable rules;
    try {
      rules = saxon.newXsltCompiler().compile(new StreamSource(Path.of(BR_FR).toFile()));
    } catch (SaxonApiException e) {
      throw new IOException("cannot compile " + BR_FR, e);
    }
    boolean allValid = true;
    for (Path file : files) {
      ZUGFeRDValidator validator = new ZUGFeRDValidator();
      String report;
      boolean valid;
      try {
        report = validator.validate(file.toString());
        valid = validator.wasCompletelyValid();
      } catch (RuntimeException e) {
        // One unreadable file is a verdict on that file; the others are still checked.
        report =
            "<validation><error>"
                + escape(e.toString())
                + "</error><summary status=\"invalid\"/></validation>";
        valid = false;
      }
      String svrl;
      try {
        svrl = brFr(saxon, rules, file);
      } catch (SaxonApiException | RuntimeException e) {
        svrl =
            "<svrl:schematron-output xmlns:svrl=\"http://purl.oclc.org/dsdl/svrl\">"
                + "<svrl:failed-assert id=\"UNREADABLE\"><svrl:text>"
                + escape(e.toString())
                + "</svrl:text></svrl:failed-assert></svrl:schematron-output>";
      }
      valid &= !svrl.contains("<svrl:failed-assert");
      allValid &= valid;
      String stem = file.getFileName().toString().replaceAll("\\.pdf$", "");
      Files.writeString(reports.resolve(stem + ".xml"), report, StandardCharsets.UTF_8);
      Files.writeString(reports.resolve(stem + ".svrl"), svrl, StandardCharsets.UTF_8);
      System.out.println(file.getFileName() + " " + (valid ? "valid" : "invalid"));
    }
    System.exit(allValid ? 0 : SOME_INVALID);
  }
}

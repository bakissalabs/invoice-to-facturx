import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.stream.Stream;
import org.mustangproject.validator.ZUGFeRDValidator;

/**
 * Validates every PDF of a directory in one JVM and writes one Mustang XML report per file.
 *
 * <p>Usage: {@code ValidateAll <input dir> <report dir>}. Prints {@code <file> valid|invalid}
 * per file and exits with 3 if any file is invalid. Any other non-zero exit is a failure of the
 * validator itself, not a verdict.
 */
public final class ValidateAll {
  private static final int SOME_INVALID = 3;

  private ValidateAll() {}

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
      allValid &= valid;
      String name = file.getFileName().toString().replaceAll("\\.pdf$", ".xml");
      Files.writeString(reports.resolve(name), report, StandardCharsets.UTF_8);
      System.out.println(file.getFileName() + " " + (valid ? "valid" : "invalid"));
    }
    System.exit(allValid ? 0 : SOME_INVALID);
  }
}

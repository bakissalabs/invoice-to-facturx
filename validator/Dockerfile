# Mustang validates Factur-X files: XSD, EN 16931 and Factur-X Schematron, and PDF/A-3 through
# the veraPDF library it embeds. The jar comes from Maven Central and is checked by SHA-256.
# The French BR-FR rules (CTC-FR) come from the FNFE-MPE's repository, compiled to XSLT 2,
# pinned by commit and SHA-256, and run by the Saxon-HE that Mustang bundles. They are fetched
# at build time, never copied here; their licence is in THIRD_PARTY_NOTICES.md.
FROM eclipse-temurin:21-jdk@sha256:a23dfdaf46f0fed2a5332565fe504fc02cfe0149ca68f6a58722ab96020cf68d AS build
ARG MUSTANG_VERSION=2.17.0
ARG MUSTANG_SHA256=c4d5379b6209fe4a52878d634237e16d6ef1442d2a8bedbcec0b4eb7e3240507
WORKDIR /build
ADD --chmod=644 --checksum=sha256:${MUSTANG_SHA256} \
    https://repo1.maven.org/maven2/org/mustangproject/Mustang-CLI/${MUSTANG_VERSION}/Mustang-CLI-${MUSTANG_VERSION}.jar \
    mustang.jar
ARG BR_FR_COMMIT=97ba0f3d4ef2abed5780e9490d5c3a2be832ab1d
ARG BR_FR_SHA256=02c9b97965438c1f587269a07daa5191b15efd3408f913b57bd35570f439ef10
ADD --chmod=644 --checksum=sha256:${BR_FR_SHA256} \
    https://raw.githubusercontent.com/fnfempe/France_RFE/${BR_FR_COMMIT}/FNFE_RFE_INVOICE/Factur-X/EN16931/2xslt/BR-FR-Flux2-Schematron-CII.xslt \
    BR-FR-Flux2-Schematron-CII.xslt
COPY ValidateAll.java .
RUN javac -cp mustang.jar -d classes ValidateAll.java

FROM eclipse-temurin:21-jre@sha256:29a28010cbba870b62ada5c495c258393aef8476c9ba886059de4901024bbd6b
WORKDIR /validator
COPY --from=build /build/mustang.jar /build/BR-FR-Flux2-Schematron-CII.xslt /build/classes/ ./
USER nobody
ENTRYPOINT ["java", "-Xmx1g", "-cp", "mustang.jar:.", "ValidateAll"]

# Supply an operator-reviewed, digest-pinned base with Python, Pillow, PDFium and eng Tesseract.
ARG OFFLINE_BASE
FROM ${OFFLINE_BASE}
COPY --chmod=0444 decoder.py /opt/decoder.py
USER 65534:65534
ENTRYPOINT ["/usr/local/bin/python","-I","-B","/opt/decoder.py"]

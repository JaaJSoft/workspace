"""The process ``rasterize_svg`` draws in: the SVG read on stdin, written to
stdout as a PNG of the size given in arguments, the data it may hold capped.

Run as a script with the standard library and cairosvg only: it never imports
the project.
"""

import sys


def cap_memory(limit, resource):
    """Hold this process to *limit* bytes of data, or end it when it cannot be.

    A limit already at or below *limit* (one the process may not raise) is
    kept; a process left with more is refused rather than drawn uncapped.
    """
    try:
        resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))
    except ValueError, OSError:
        soft, _ = resource.getrlimit(resource.RLIMIT_DATA)
        if soft == resource.RLIM_INFINITY or soft > limit:
            sys.exit("MemoryError: the memory cap could not be set")


def main(argv):
    width, height, limit = (int(value) for value in argv[1:4])
    try:
        import resource
    except ImportError:
        # Windows has no rlimits: a development machine draws uncapped.
        pass
    else:
        cap_memory(limit, resource)

    import cairosvg

    sys.stdout.buffer.write(
        cairosvg.svg2png(
            bytestring=sys.stdin.buffer.read(),
            output_width=width,
            output_height=height,
            background_color="white",
        )
    )


if __name__ == "__main__":
    main(sys.argv)

"""Compile and load a native Python extension without network or root access."""

import importlib.util
import json
import shutil
import subprocess
import sysconfig
import tempfile
from pathlib import Path

SOURCE = """
#include <Python.h>
static PyObject *answer(PyObject *self, PyObject *args) {
    return PyLong_FromLong(42);
}
static PyMethodDef methods[] = {
    {"answer", answer, METH_NOARGS, NULL}, {NULL, NULL, 0, NULL}
};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "fc_toolchain_check", NULL, -1, methods
};
PyMODINIT_FUNC PyInit_fc_toolchain_check(void) {
    return PyModule_Create(&module);
}
"""


def main():
    compiler = shutil.which("cc")
    assert compiler, "The training image must include a C compiler for bundled CUDA kernels"
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        source = folder / "check.c"
        source.write_text(SOURCE)
        library = folder / ("fc_toolchain_check" + sysconfig.get_config_var("EXT_SUFFIX"))
        subprocess.run(
            [
                compiler,
                "-shared",
                "-fPIC",
                "-I" + sysconfig.get_path("include"),
                str(source),
                "-o",
                str(library),
            ],
            check=True,
            timeout=30,
        )
        spec = importlib.util.spec_from_file_location("fc_toolchain_check", library)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.answer() == 42
    print(json.dumps({"native_extension_compiled_and_loaded": True, "compiler": compiler}))


if __name__ == "__main__":
    main()

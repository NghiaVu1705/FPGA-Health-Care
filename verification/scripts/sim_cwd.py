"""Run the simulator in its own directory, including FST/VCD side effects."""
import os
import sys

os.chdir(sys.argv[1])
os.execvp(sys.argv[2], sys.argv[2:])

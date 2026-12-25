"""Process exit codes shared by the commands and the guided flows."""

EXIT_DONE = 0  # finished
EXIT_STOPPED = 1  # cancelled, not connected, or no answer: nothing went wrong, but not done
EXIT_ERROR = 2  # an expected error

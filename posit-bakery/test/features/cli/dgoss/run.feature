@functional
Feature: dgoss run

    @image_build
    Scenario: Running dgoss tests against basic images
        Given I call bakery build
        * in a temp basic context
        When I execute the command
        Then The command succeeds

        Given I call bakery dgoss run
        * in a temp basic context
        When I execute the command
        Then The command succeeds
        * the stderr output includes:
            | Tests completed |
        * the context includes files:
            | results/dgoss/test-image/test-image-1-0-0-minimal-ubuntu-22-04.json  |
            | results/dgoss/test-image/test-image-1-0-0-standard-ubuntu-22-04.json |
        * the basic images are removed

    @image_build
    Scenario: Running dgoss tests against with-macros images
        Given I call bakery build
        * in a temp with-macros context
        When I execute the command
        Then The command succeeds

        Given I call bakery dgoss run
        * in a temp with-macros context
        When I execute the command
        Then The command succeeds
        * the stderr output includes:
            | Tests completed |
        * the context includes files:
            | results/dgoss/test-image/test-image-1-0-0-minimal-ubuntu-22-04.json  |
            | results/dgoss/test-image/test-image-1-0-0-standard-ubuntu-22-04.json |
        * the with-macros images are removed

    @image_build
    Scenario: Running dgoss tests against matrix images
        Given I call bakery build
        * in a temp matrix context
        * with the arguments:
            | --matrix-versions | only |
        When I execute the command
        Then The command succeeds

        Given I call bakery dgoss run
        * in a temp matrix context
        * with the arguments:
            | --matrix-versions | only |
        When I execute the command
        Then The command succeeds
        * the stderr output includes:
            | Tests completed |
        * the matrix images are removed

    @image_build
    Scenario: Running dgoss tests against images that install uv and Python in the final image
        # Re-render so the build exercises the current macros, not the committed files
        Given I call bakery update files
        * in a temp with-uv-macros context
        * with the arguments:
            | --all |
        When I execute the command
        Then The command succeeds

        Given I call bakery build
        * in a temp with-uv-macros context
        * with the arguments:
            | --matrix-versions | include |
        When I execute the command
        Then The command succeeds

        Given I call bakery dgoss run
        * in a temp with-uv-macros context
        * with the arguments:
            | --matrix-versions | include |
        When I execute the command
        Then The command succeeds
        * the stderr output includes:
            | Tests completed |
        * the context includes files:
            | results/dgoss/uv-image/uv-image-1-0-0-ubuntu-24-04.json |
        * the context includes a file matching results/dgoss/uv-matrix/*.json
        * the with-uv-macros images are removed

    Scenario: Running dgoss with no matching targets fails
        Given I call bakery dgoss run
        * in a temp basic context
        * with the arguments:
            | --image-name | nonexistent |
        When I execute the command
        Then The command fails
        * the stderr output includes:
            | No image targets to |

    Scenario: The deprecated 'run dgoss' command warns and points to 'dgoss run'
        Given I call bakery run dgoss
        * in a temp basic context
        * with the arguments:
            | --image-name | nonexistent |
        When I execute the command
        Then The command fails
        * the stderr output includes:
            | deprecated |
            | dgoss run  |

import pytest
from pydantic import ValidationError

from posit_bakery.config import ImageVersionOS
from posit_bakery.config.image.build_os import SUPPORTED_OS

pytestmark = [
    pytest.mark.unit,
    pytest.mark.config,
]


class TestImageVersionOS:
    def test_name_required(self):
        """Test that an ImageVersionOS object requires a name."""
        with pytest.raises(ValidationError, match="Field required"):
            ImageVersionOS()

    @pytest.mark.parametrize(
        "name,extension,tag_display_name,major,codename",
        [
            ("Ubuntu 24.04", "ubuntu2404", "ubuntu-24.04", "24", "noble"),
            ("Ubuntu 22.04", "ubuntu2204", "ubuntu-22.04", "22", "jammy"),
            ("Ubuntu 26.04", "ubuntu2604", "ubuntu-26.04", "26", "resolute"),
        ],
    )
    def test_valid_name_only(self, name, extension, tag_display_name, major, codename):
        """Test creating an ImageVersionOS object with only the name does not raise an exception.

        Test that the default values for extension and tagDisplayName are set correctly.
        Test that the primary field defaults to False.
        """
        i = ImageVersionOS(name=name)

        assert not i.primary
        assert i.extension == extension
        assert i.tagDisplayName == tag_display_name
        assert i.buildOS == SUPPORTED_OS["ubuntu"][major]
        assert i.buildOS.codename == codename

    def test_valid(self):
        """Test creating a valid ImageVersionOS object with all fields."""
        i = ImageVersionOS(name="Ubuntu 24.04", extension="ubuntu", tagDisplayName="noble", primary=True)

        assert i.primary
        assert i.extension == "ubuntu"
        assert i.tagDisplayName == "noble"
        assert i.buildOS == SUPPORTED_OS["ubuntu"]["24"]

    def test_extension_validation(self):
        """Test that the extension field only allows alphanumeric characters, underscores, and hyphens."""
        with pytest.raises(ValidationError):
            ImageVersionOS(name="Ubuntu 24.04", extension="invalid_extension!")

    def test_tag_display_name_validation(self):
        """Test that the tagDisplayName field only allows alphanumeric characters, underscores, hyphens, and periods."""
        with pytest.raises(ValidationError):
            ImageVersionOS(name="Ubuntu 24.04", tagDisplayName="invalid tag name!")

    @pytest.mark.parametrize(
        "input_url,is_valid",
        [
            pytest.param(
                "https://cdn.rstudio.com/connect/2025.03/rstudio-connect_2025.03.0~ubuntu24_amd64.deb",
                True,
                id="standard-debian-url",
            ),
            pytest.param(
                "https://cdn.rstudio.com/connect/2025.03/rstudio-connect-2025.03.0.el8.x86_64.rpm",
                True,
                id="standard-rhel-url",
            ),
            pytest.param(
                "https://cdn.rstudio.com/connect/2025.03/rstudio-connect_2025.03.0~ubuntu24_$TARGETARCH.deb",
                True,
                id="generalized-debian-url",
            ),
            pytest.param(
                "https://cdn.rstudio.com/connect/2025.03/rstudio-connect-2025.03.0.el8.$TARGETARCH.rpm",
                True,
                id="generalized-rhel-url",
            ),
            pytest.param(
                "https://cdn.rstudio.com/connect/2025.03/rstudio-connect_2025.03.0~ubuntu24_${TARGETARCH}.deb",
                True,
                id="generalized-debian-url-with-brackets",
            ),
            pytest.param(
                "https://cdn.rstudio.com/connect/2025.03/rstudio-connect-2025.03.0.el8.${TARGETARCH}.rpm",
                True,
                id="generalized-rhel-url-with-brackets",
            ),
            pytest.param("invalid_url", False, id="not-a-url"),
            pytest.param(
                "https://cdn.rstudio.com/connect/2025.03/rstudio-connect^2025.03.0[ubuntu24]_amd64.deb",
                False,
                id="invalid-standard-with-invalid-characters",
            ),
            pytest.param(
                "https://cdn.rstudio.com/connect/2025.03/rstudio-connect^2025.03.0[ubuntu24]_$TARGETARCH.deb",
                False,
                id="invalid-generalized-with-invalid-characters",
            ),
        ],
    )
    def test_artifactDownloadURL_regex_pattern(self, input_url, is_valid):
        """Test that the artifactDownloadURL field validates URLs correctly."""
        if is_valid:
            os = ImageVersionOS(name="Ubuntu 24.04", artifactDownloadURL=input_url)
            assert os.artifactDownloadURL == input_url
        else:
            with pytest.raises(ValidationError):
                ImageVersionOS(name="Ubuntu 24.04", artifactDownloadURL=input_url)

    def test_hash(self):
        """Test that the hash method returns a unique hash based on the name."""
        os1 = ImageVersionOS(name="Ubuntu 24.04")
        os2 = ImageVersionOS(name="Ubuntu 24.04")
        os3 = ImageVersionOS(name="Ubuntu 26.04")

        assert hash(os1) == hash(os2)
        assert hash(os1) != hash(os3)

    def test_equality(self):
        """Test that the equality operator compares based on name."""
        os1 = ImageVersionOS(name="Ubuntu 24.04")
        os2 = ImageVersionOS(name="Ubuntu 24.04", primary=True)
        os3 = ImageVersionOS(name="Ubuntu 26.04")

        assert os1 == os2
        assert os1 != os3
        assert os2 != os3

    @pytest.mark.parametrize(
        "input_name,expected_build_os",
        [
            ("Ubuntu 22.04", SUPPORTED_OS["ubuntu"]["22"]),
            ("Ubuntu 22", SUPPORTED_OS["ubuntu"]["22"]),
            ("Ubuntu 24.04", SUPPORTED_OS["ubuntu"]["24"]),
            ("Ubuntu 24", SUPPORTED_OS["ubuntu"]["24"]),
            ("Ubuntu 26.04", SUPPORTED_OS["ubuntu"]["26"]),
            ("Ubuntu 26", SUPPORTED_OS["ubuntu"]["26"]),
            ("Ubuntu", SUPPORTED_OS["ubuntu"]["26"]),
            ("Debian 11", SUPPORTED_OS["debian"]["11"]),
            ("Debian 11.0", SUPPORTED_OS["debian"]["11"]),
            ("Debian", SUPPORTED_OS["debian"]["13"]),
            ("RHEL 10", SUPPORTED_OS["rhel"]["10"]),
            ("Red Hat 10", SUPPORTED_OS["rhel"]["10"]),
            ("RHEL", SUPPORTED_OS["rhel"]["10"]),
            ("RH 9", SUPPORTED_OS["rhel"]["9"]),
            ("EL8", SUPPORTED_OS["rhel"]["8"]),
            ("UBI 10", SUPPORTED_OS["rhel"]["10"]),
            ("UBI", SUPPORTED_OS["rhel"]["10"]),
            ("Alma 9", SUPPORTED_OS["alma"]["9"]),
            ("AlmaLinux 8", SUPPORTED_OS["alma"]["8"]),
            ("Alma Linux", SUPPORTED_OS["alma"]["10"]),
            ("Rocky Linux 10", SUPPORTED_OS["rocky"]["10"]),
            ("Rocky 9", SUPPORTED_OS["rocky"]["9"]),
            ("Rocky", SUPPORTED_OS["rocky"]["10"]),
        ],
    )
    def test_populate_build_os(self, input_name, expected_build_os):
        """Test that the buildOS field is correctly populated based on the name."""
        os = ImageVersionOS(name=input_name)

        assert os.buildOS == expected_build_os

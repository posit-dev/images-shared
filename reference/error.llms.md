# error

`error`

Usage

## Classes

| Name | Description |
|----|----|
| [BakeryBuildErrorGroup](#BakeryBuildErrorGroup) | Group of tool runtime errors |
| [BakeryError](#BakeryError) | Base class for all Bakery exceptions |
| [BakeryFileError](#BakeryFileError) | Generic error for file/directory issues |
| [BakeryFilterError](#BakeryFilterError) | Invalid CLI filter pattern. |
| [BakeryRenderError](#BakeryRenderError) | Generic error for rendering issues |
| [BakeryRenderErrorGroup](#BakeryRenderErrorGroup) | Group of template errors |
| [BakeryTemplateError](#BakeryTemplateError) | Generic error for template issues |
| [BakeryToolError](#BakeryToolError) | Generic error for external tool issues |
| [BakeryToolNotFoundError](#BakeryToolNotFoundError) | Error for an expected tool not being found |
| [BakeryToolRuntimeErrorGroup](#BakeryToolRuntimeErrorGroup) | Group of tool runtime errors |

### BakeryBuildErrorGroup

Group of tool runtime errors

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L178-L195)

``` python
BakeryBuildErrorGroup()
```

### BakeryError

Base class for all Bakery exceptions

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L9-L12)

``` python
BakeryError()
```

### BakeryFileError

Generic error for file/directory issues

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L83-L102)

``` python
BakeryFileError(message=None, filepath=None)
```

### BakeryFilterError

Invalid CLI filter pattern.

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L15-L21)

``` python
BakeryFilterError()
```

Subclasses `typer.BadParameter` so the CLI reports a one-line usage error instead of a traceback.

### BakeryRenderError

Generic error for rendering issues

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L30-L67)

``` python
BakeryRenderError(
    cause,
    context=None,
    image=None,
    version=None,
    variant=None,
    template=None,
    destination=None
)
```

### BakeryRenderErrorGroup

Group of template errors

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L70-L80)

``` python
BakeryRenderErrorGroup()
```

### BakeryTemplateError

Generic error for template issues

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L24-L27)

``` python
BakeryTemplateError()
```

### BakeryToolError

Generic error for external tool issues

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L105-L111)

``` python
BakeryToolError(message=None, tool_name=None)
```

### BakeryToolNotFoundError

Error for an expected tool not being found

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L114-L117)

``` python
BakeryToolNotFoundError(message=None, tool_name=None)
```

### BakeryToolRuntimeErrorGroup

Group of tool runtime errors

Usage

[Source](https://github.com/posit-dev/images-shared/blob/main/posit_bakery/error.py#L165-L175)

``` python
BakeryToolRuntimeErrorGroup()
```

Back to top

# jsonplaceholder.typicode.com API

Inferred by **apiharvest 0.2.1** from **15** API calls (18 requests in `jsonplaceholder.har`). Only observed behaviour is described.

| Endpoints | Paths | Hosts | Auth |
|---:|---:|---|---|
| 13 | 9 | `https://jsonplaceholder.typicode.com` | none seen |

## Endpoints

| Method | Path | Calls | Status | Returns |
|---|---|---:|---|---|
| `GET` | [`/albums/{album_id}/photos`](#list-album-photos) | 1 | 200 | `Photo[]` |
| `GET` | [`/comments`](#list-comments) | 1 | 200 | `Comment[]` |
| `GET` | [`/posts`](#list-posts) | 1 | 200 | `Post[]` |
| `POST` | [`/posts`](#create-post) | 1 | 201 | `Post` |
| `GET` | [`/posts/{post_id}`](#get-post) | 2 | 200 | `Post` |
| `PUT` | [`/posts/{post_id}`](#replace-post) | 1 | 200 | `Post` |
| `PATCH` | [`/posts/{post_id}`](#update-post) | 1 | 200 | `Post` |
| `DELETE` | [`/posts/{post_id}`](#delete-post) | 1 | 200 | `object` |
| `GET` | [`/posts/{post_id}/comments`](#list-post-comments) | 1 | 200 | `Comment[]` |
| `GET` | [`/todos`](#list-todos) | 1 | 200 | `Todo[]` |
| `GET` | [`/users`](#list-users) | 1 | 200 | `User[]` |
| `GET` | [`/users/{user_id}`](#get-user) | 2 | 200 | `User` |
| `GET` | [`/users/{user_id}/todos`](#list-user-todos) | 1 | 200 | `Todo[]` |

## Details

<a id="list-album-photos"></a>

### `GET /albums/{album_id}/photos`

List album photos · 1 call · tag `albums`

| Parameter | In | Type | Required |
|---|---|---|---|
| `album_id` | path | `integer` | yes |
| `_limit` | query | `integer` | yes |

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  Photo[]
  ```

<a id="list-comments"></a>

### `GET /comments`

List comments · 1 call · tag `comments`

| Parameter | In | Type | Required |
|---|---|---|---|
| `postId` | query | `integer` | yes |

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  Comment[]
  ```

**Needs a value from an earlier response**

- `postId` ← `[].id` of `GET /posts`

<a id="list-posts"></a>

### `GET /posts`

List posts · 1 call · tag `posts`

| Parameter | In | Type | Required |
|---|---|---|---|
| `_limit` | query | `integer` | yes |

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  Post[]
  ```

<a id="create-post"></a>

### `POST /posts`

Create post · 1 call · tag `posts`

**Request body** · `application/json` · required

```ts
CreatePostRequest
```

**Responses**

- `201 Created` · seen 1× · `application/json`

  ```ts
  Post
  ```

**Needs a value from an earlier response**

- `userId` ← `[].id` of `GET /users`

<a id="get-post"></a>

### `GET /posts/{post_id}`

Get post · 2 calls · tag `posts`

| Parameter | In | Type | Required |
|---|---|---|---|
| `post_id` | path | `integer` | yes |

**Responses**

- `200 OK` · seen 2× · `application/json`

  ```ts
  Post
  ```

**Needs a value from an earlier response**

- `post_id` ← `[].id` of `GET /posts`

<a id="replace-post"></a>

### `PUT /posts/{post_id}`

Replace post · 1 call · tag `posts`

| Parameter | In | Type | Required |
|---|---|---|---|
| `post_id` | path | `integer` | yes |

**Request body** · `application/json` · required

```ts
Post
```

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  Post
  ```

**Needs a value from an earlier response**

- `post_id` ← `[].id` of `GET /posts`
- `id` ← `[].id` of `GET /posts`
- `userId` ← `[].id` of `GET /users`

<a id="update-post"></a>

### `PATCH /posts/{post_id}`

Update post · 1 call · tag `posts`

| Parameter | In | Type | Required |
|---|---|---|---|
| `post_id` | path | `integer` | yes |

**Request body** · `application/json` · required

```ts
UpdatePostRequest
```

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  Post
  ```

**Needs a value from an earlier response**

- `post_id` ← `[].id` of `GET /posts`

<a id="delete-post"></a>

### `DELETE /posts/{post_id}`

Delete post · 1 call · tag `posts`

| Parameter | In | Type | Required |
|---|---|---|---|
| `post_id` | path | `integer` | yes |

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  object
  ```

**Needs a value from an earlier response**

- `post_id` ← `[].id` of `GET /posts`

<a id="list-post-comments"></a>

### `GET /posts/{post_id}/comments`

List post comments · 1 call · tag `posts`

| Parameter | In | Type | Required |
|---|---|---|---|
| `post_id` | path | `integer` | yes |

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  Comment[]
  ```

**Needs a value from an earlier response**

- `post_id` ← `[].id` of `GET /posts`

<a id="list-todos"></a>

### `GET /todos`

List todos · 1 call · tag `todos`

| Parameter | In | Type | Required |
|---|---|---|---|
| `userId` | query | `integer` | yes |
| `completed` | query | `boolean` | yes |

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  Todo[]
  ```

**Needs a value from an earlier response**

- `userId` ← `[].id` of `GET /users`

<a id="list-users"></a>

### `GET /users`

List users · 1 call · tag `users`

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  User[]
  ```

<a id="get-user"></a>

### `GET /users/{user_id}`

Get user · 2 calls · tag `users`

| Parameter | In | Type | Required |
|---|---|---|---|
| `user_id` | path | `integer` | yes |

**Responses**

- `200 OK` · seen 2× · `application/json`

  ```ts
  User
  ```

**Needs a value from an earlier response**

- `user_id` ← `[].userId` of `GET /posts`

<a id="list-user-todos"></a>

### `GET /users/{user_id}/todos`

List user todos · 1 call · tag `users`

| Parameter | In | Type | Required |
|---|---|---|---|
| `user_id` | path | `integer` | yes |

**Responses**

- `200 OK` · seen 1× · `application/json`

  ```ts
  Todo[]
  ```

**Needs a value from an earlier response**

- `user_id` ← `[].id` of `GET /users`

## Schemas

### Post

```ts
{
  userId: integer
  id: integer
  title: string
  body: string
}
```

### UserAddressGeo

```ts
{ lat: string, lng: string }
```

### UserAddress

```ts
{
  street: string
  suite: string
  city: string
  zipcode: string
  geo: UserAddressGeo
}
```

### UserCompany

```ts
{ name: string, catchPhrase: string, bs: string }
```

### User

```ts
{
  id: integer
  name: string
  username: string
  email: string<email>
  address: UserAddress
  phone: string
  website: string
  company: UserCompany
}
```

### Photo

```ts
{
  albumId: integer
  id: integer
  title: string
  url: string<uri>
  thumbnailUrl: string<uri>
}
```

### Comment

```ts
{
  postId: integer
  id: integer
  name: string
  email: string<email>
  body: string
}
```

### Todo

```ts
{
  userId: integer
  id: integer
  title: string
  completed: boolean
}
```

### CreatePostRequest

```ts
{ title: string, body: string, userId: integer }
```

### UpdatePostRequest

```ts
{ title: string }
```

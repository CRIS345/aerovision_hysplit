from pydantic import BaseModel

class City(BaseModel):
    id: int
    name: str
    description: str | None = None
    population: int | None = None

    

    